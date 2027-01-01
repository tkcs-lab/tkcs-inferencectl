"""Simulate macOS at the command/socket boundary, using real temporary files and flock."""

from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock

import controller as ctl
import deploy
from tests import runtime_fixture as granite
import macos
from macos import Layout, Mac, Refused


class SimulatedHost:
    def __init__(self, mac):
        self.mac = mac
        self.jobs = {}  # absent = unloaded, None = loaded but dormant
        self.extra = {}
        self.uids = {}
        self.changes = []
        self.endpoints = {}
        self.failure = None
        self.domain = True
        self.unhealthy = set()
        self.stuck = False
        self.disabled = ""
        self.granite_health = json.dumps(dict(status="ok", model=granite.MODEL,
                                              revision=granite.REVISION, mlx_vlm=granite.MLX_VLM))
        self.timeout = False
        self.stuck_endpoint = False

    def processes(self):
        table = {os.getpid(): (1, "tkcs-inferencectl")}
        if self.jobs.get("ollama"):
            table[41] = (1, "/local/bin/ollama serve")
            table[42] = (41, "/local/bin/ollama runner --model /cache/file")
        if self.jobs.get("granite"):
            table[51] = (1, "/bin/bash /local/start-model.sh")
            table[52] = (51, "python /local/serve_granite.py")
        return {**table, **self.extra}

    def listening(self, port):
        name = next(n for n in macos.RUNTIMES if self.mac.layout.initial_site[n]["port"] == port)
        if name in self.endpoints:
            return self.endpoints[name]
        if self.jobs.get(name):
            return 41 if name == "ollama" else 52
        return None

    def connect(self, address, timeout):
        if not self.listening(address[1]):
            raise ConnectionRefusedError
        return MagicMock()

    def launchctl(self, action, *args):
        if not self.domain:
            return 113, "", "Could not find domain"
        if list(args) == [self.mac.domain]:
            return 0, self.disabled, ""
        name = "ollama" if "name.tkcs.ollama" in args[-1] else "granite"
        path = self.mac.layout.agents[name]
        label = "name.tkcs." + name
        if action == "bootstrap":
            assert args == (self.mac.domain, str(path))
        else:
            assert args == (f"{self.mac.domain}/{label}",)
        if action == "print":
            if name not in self.jobs:
                return 113, "", f'Could not find service "{label}" in domain for user gui: 501'
            pid = self.jobs[name]
            state = "not running" if pid is None else "running"
            data = f"\tpath = {path}\n\tstate = {state}\n"
            data += f"\tpid = {pid}\n" if pid else ""
            return 0, f"{args[0]} = {{\n{data}}}\n", ""
        self.changes.append((action, name))
        if self.failure == action:
            return 5, "", "private launch error"
        if action == "bootout":
            del self.jobs[name]
            if self.stuck_endpoint:
                self.endpoints[name] = 99
            if self.stuck:
                self.extra[42] = (1, "ollama runner --model residual")
        elif action == "bootstrap":
            assert name not in self.jobs
            self.jobs[name] = None
        elif action == "kickstart":
            assert self.jobs[name] is None
            self.jobs[name] = 41 if name == "ollama" else 51
        else:
            raise AssertionError(action)
        return 0, "", ""

    def run(self, argv, deadline=None, timeout=5):
        def result(code=0, out="", err=""):
            return subprocess.CompletedProcess(argv, code, out, err)

        if argv[0] == "/bin/launchctl":
            return result(*self.launchctl(*argv[1:]))
        if argv[0] == "/bin/ps":
            return result(out="".join(f"{p} {parent} {self.uids.get(p, os.getuid())} Mon Jan  1 12:00:00 2024 {cmd}\n"
                                      for p, (parent, cmd) in self.processes().items()))
        if argv[0] == "/usr/sbin/lsof":
            site = self.mac.layout.initial_site
            if argv[3] == "-iTCP":
                pid = int(argv[4][2:])
                name = next(n for n, owner in self.jobs.items() if owner == pid)
                port = site[name]["port"]
                if self.listening(port) != pid:
                    return result(1)
            else:
                port = int(argv[3].split(":")[1])
                pid = self.listening(port)
            address = next(site[n]["bind"] for n in macos.RUNTIMES if site[n]["port"] == port)
            return result(out=f"p{pid}\nf5\nn{address}:{port}\n") if pid else result(1)
        if argv[0] == "/usr/bin/curl":
            assert "--noproxy" in argv and "-q" == argv[1]
            name = "ollama" if argv[-1].endswith("/api/ps") else "granite"
            if name in self.unhealthy:
                return result(out="busy\n503")
            if name == "ollama":
                return result(out='{"models":[{"name":"qwen4:coder64k","extra":"private"}]}\n200')
            assert argv[-1].endswith("/healthz")
            if self.timeout:
                return result(28)
            return result(out=self.granite_health + "\n200")
        if argv[0] == "/usr/sbin/sysctl":
            return result(out="1" if argv[-1].startswith("kern.") else "used = 20.00M")
        if argv[0] == "/usr/bin/tail":
            assert argv[1:3] == ["-n", "100"]
            return result(out="log line\n")
        raise AssertionError(argv)


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = self.home = Path(tmp.name)
        layout = self.layout = Layout(home)
        self.settings = layout.initial_site = dict(
            hub_cache=str(home / ".cache/huggingface/hub"),
            ollama=dict(bind="192.0.2.10", probe="192.0.2.10", port=11434),
            granite=dict(bind="192.0.2.10", probe="192.0.2.10", port=8095))
        self.mac = Mac(layout)
        self.host = SimulatedHost(self.mac)
        layout.root.mkdir(parents=True, mode=0o700)
        self.path = layout.agents["ollama"]
        self.path.parent.mkdir(parents=True)
        self.granite = layout.releases / "granite-docling-v2-2b-r1"
        self.granite.mkdir(parents=True, mode=0o700)
        (home / "ollama").write_text("#!/bin/sh\nexit 1\n")
        (home / "ollama").chmod(0o700)
        self.cache = home / ".cache/huggingface/hub"
        granite.prepare(self)
        self.original = plistlib.dumps({
            "Label": "name.tkcs.ollama",
            "ProgramArguments": [str(home / "ollama"), "serve"],
            "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False},
            "EnvironmentVariables": {"OLLAMA_HOST": "192.0.2.10:11434", "OLLAMA_KEEP_ALIVE": "-1", "TEST": "private"},
            "StandardOutPath": str(home / "stdout"),
            "StandardErrorPath": str(home / "stderr"),
        }, fmt=plistlib.FMT_BINARY)
        self.path.write_bytes(self.original)
        self.path.chmod(0o644)
        for mock in (patch.object(ctl, "worker_home", return_value=home),
                     patch.object(macos, "run", self.host.run),
                     patch.object(macos.socket, "socket"),
                     patch.object(macos.socket, "create_connection", self.host.connect)):
            mock.start()
            self.addCleanup(mock.stop)

    def install(self):
        with self.layout.lock():
            deploy.install(self.mac, self.granite)


class Transitions(Fixture):
    def setUp(self):
        super().setUp()
        self.install()
        self.journal = ctl.Journal(self.layout)

    def select(self, mode, **kwargs):
        return ctl.transition(self.mac, mode, **kwargs)

    def report(self):
        return ctl.status(self.mac)

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch.object(sys, "stdin", None):
            code = ctl.main(args)
        return code, out.getvalue(), err.getvalue()

    def test_both_agents_registered_at_login_remain_dormant_until_selected(self):
        self.host.jobs = {"ollama": None, "granite": None}
        self.select("standby")
        self.assertEqual(self.report()["observed_mode"], "standby")
        self.assertFalse(self.host.changes)
        self.select("documents")
        self.assertEqual(self.report()["observed_mode"], "documents")
        self.select("coding", drained=True)
        self.assertEqual(self.host.changes, [
            ("bootout", "granite"), ("bootstrap", "granite"), ("kickstart", "granite"),
            ("bootout", "granite"), ("bootout", "ollama"),
            ("bootstrap", "ollama"), ("kickstart", "ollama")])

    def test_round_trip_and_standby(self):
        self.host.jobs["ollama"] = None  # login auto-registration
        self.select("coding")
        self.select("documents", drained=True)
        self.assertEqual(self.report()["observed_mode"], "documents")
        self.select("coding", drained=True)
        self.assertEqual(self.report()["observed_mode"], "coding")
        self.select("standby", drained=True)
        self.assertEqual(self.host.changes, [
            ("bootout", "ollama"), ("bootstrap", "ollama"), ("kickstart", "ollama"),
            ("bootout", "ollama"), ("bootstrap", "granite"), ("kickstart", "granite"),
            ("bootout", "granite"), ("bootstrap", "ollama"), ("kickstart", "ollama"),
            ("bootout", "ollama")])
        self.assertTrue(self.report()["healthy"])
        self.assertEqual(self.host.jobs, {})

    def test_documents_standby_and_idempotence(self):
        self.select("documents")
        audit = self.journal.log.read_bytes()
        self.select("documents")
        self.assertEqual(self.journal.log.read_bytes(), audit)
        self.select("standby", drained=True)
        self.select("standby")
        self.assertEqual(len(self.host.changes), 3)
        self.assertEqual(self.report()["observed_mode"], "standby")

    def test_dry_run_and_required_acknowledgement(self):
        self.host.jobs["ollama"] = 41
        self.assertIn("--drained", self.select("documents", dry_run=True))
        self.assertFalse(self.journal.log.exists())
        for mode in ("standby", "documents"):
            with self.assertRaisesRegex(Refused, "--drained"):
                self.select(mode)
        self.assertFalse(self.journal.path.exists())
        self.assertFalse(self.host.changes)

    def test_competing_process_and_busy_status(self):
        with self.layout.lock():
            self.journal.record("coding")
            report = self.report()
            self.assertTrue(report["busy"])
            self.assertEqual(report["transition_state"], "in_progress")
            child = subprocess.run([sys.executable, "-c", """
from controller import transition
from macos import Mac, Layout, Refused
from pathlib import Path
import sys
try:
    transition(Mac(Layout(Path(sys.argv[1]))), "documents")
except Refused as exc:
    print(exc)
""", str(self.home)], cwd=deploy.SOURCE, stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=5, check=True)
            self.assertIn("holds the lock", child.stdout)

    def test_failed_bootout(self):
        self.host.jobs["ollama"] = 41
        self.host.failure = "bootout"
        with self.assertRaises(Refused):
            self.select("documents", drained=True)
        self.assertEqual(self.host.changes, [("bootout", "ollama")])
        report = self.report()
        self.assertEqual(report["requested_mode"], "documents")
        self.assertEqual(report["observed_mode"], "coding")
        self.assertFalse(report["healthy"])
        self.assertNotIn("private", self.journal.log.read_text())

    def test_runner_and_port_must_disappear(self):
        self.host.stuck = True
        self.host.jobs["ollama"] = 41
        with patch.object(ctl, "STOP_TIMEOUT", 0.1), self.assertRaisesRegex(Refused, "fully stop"):
            self.select("documents", drained=True)
        self.assertEqual(self.host.changes, [("bootout", "ollama")])
        self.host.extra[42] = (1, "renamed worker process")
        with self.assertRaisesRegex(Refused, "PIDs"):
            self.select("documents", recover=True)
        self.host.extra.clear()
        self.host.endpoints["ollama"] = 98
        with self.assertRaisesRegex(Refused, "unmanaged"):
            self.select("documents")
        self.assertEqual(len(self.host.changes), 1)

    def test_endpoint_lingers_after_all_tracked_processes_exit(self):
        self.host.jobs["granite"] = 51
        self.host.stuck_endpoint = True
        with patch.object(ctl, "STOP_TIMEOUT", 0.1), self.assertRaisesRegex(Refused, "fully stop"):
            self.select("coding", drained=True)
        self.assertEqual(self.host.changes, [("bootout", "granite")])

    def test_disabled_target_and_incomplete_cache_refused_before_stop(self):
        self.host.jobs["ollama"] = 41
        self.host.disabled = '"name.tkcs.granite" => disabled'
        with self.assertRaisesRegex(Refused, "disabled"):
            self.select("documents", drained=True)
        self.host.disabled = ""
        (self.snapshot / "config.json").unlink()
        with self.assertRaisesRegex(Refused, "cache"):
            self.select("documents", drained=True)
        self.assertFalse(self.host.changes)

    def test_incomplete_release_layout_refused_before_any_launchctl_change(self):
        self.host.jobs["ollama"] = 41
        for filename in ("start-model.sh", "serve_granite.py", "model.json", ".venv/bin/python",
                         ".venv/pyvenv.cfg", ".venv/bin/activate"):
            with self.subTest(filename=filename):
                path = self.granite / filename
                saved = path.rename(path.with_suffix(".missing"))
                try:
                    with self.assertRaises(Refused):
                        self.select("documents", drained=True)
                finally:
                    saved.rename(path)
        self.assertFalse(self.host.changes)
        self.assertFalse(self.journal.path.exists())

    def test_all_snapshot_assets_required_before_stop(self):
        self.host.jobs["ollama"] = 41
        for filename in granite.ASSET_BYTES:
            with self.subTest(filename=filename):
                path = self.snapshot / filename
                content = path.read_bytes()
                path.write_bytes(content[:-1])
                with self.assertRaisesRegex(Refused, "cache"):
                    self.select("documents", drained=True)
                path.write_bytes(content)
        weights = self.snapshot / "model.safetensors"
        weights.unlink()
        weights.symlink_to(self.cache / "blobs/missing")
        with self.assertRaisesRegex(Refused, "cache"):
            self.select("documents", drained=True)
        self.assertFalse(self.host.changes)

    def test_hub_blob_link_allowed_but_redirected_asset_rejected(self):
        self.host.jobs["ollama"] = 41
        weights = self.snapshot / "model.safetensors"
        blobs = self.snapshot.parent.parent / "blobs"
        blobs.mkdir()
        blob = weights.rename(blobs / "cache-blob")
        weights.symlink_to("../../blobs/cache-blob")
        self.select("documents", dry_run=True)
        weights.unlink()
        weights.symlink_to(blob.rename(self.home / "other-weights"))
        with self.assertRaisesRegex(Refused, "cache link"):
            self.select("documents", drained=True)
        self.assertFalse(self.host.changes)

    def test_model_json_must_describe_the_exact_configured_snapshot(self):
        self.host.jobs["ollama"] = 41
        metadata = self.granite / "model.json"
        wrong = self.snapshot.parent / "another"
        wrong.symlink_to(self.snapshot, target_is_directory=True)
        for key in self.info:
            for replacement in (None, str(wrong) if key == "path" else "unexpected"):
                info = self.info.copy()
                if replacement is None:
                    del info[key]
                else:
                    info[key] = replacement
                metadata.write_text(json.dumps(info))
                with self.subTest(key=key, replacement=replacement), self.assertRaises(Refused):
                    self.select("documents", drained=True)
        for content in ('{"repo": "other", ' + json.dumps(self.info)[1:], "[]", "{"):
            metadata.write_text(content)
            with self.assertRaises(Refused):
                self.select("documents", drained=True)
        metadata.write_text(json.dumps(self.info, sort_keys=True))
        real = self.snapshot.rename(self.snapshot.parent / "different-revision")
        self.snapshot.symlink_to(real, target_is_directory=True)
        with self.assertRaisesRegex(Refused, "pinned cache"):
            self.select("documents", drained=True)
        self.assertFalse(self.host.changes)

    def test_reviewed_launcher_and_adapter_cannot_drift(self):
        self.host.jobs["ollama"] = 41
        for name in granite.SCRIPTS:
            path = self.granite / name
            content = path.read_bytes()
            path.write_bytes(content + b"\n")
            with self.assertRaisesRegex(Refused, "changed Granite"):
                self.select("documents", drained=True)
            path.write_bytes(content)
        self.assertFalse(self.host.changes)

    def test_environment_versions_and_imports_checked_before_stop(self):
        self.host.jobs["ollama"] = 41
        for path in self.site.glob("*.dist-info/METADATA"):
            original = path.read_text()
            path.write_text(original.replace("Version: ", "Version: 999."))
            with self.subTest(path=path), self.assertRaisesRegex(Refused, "versions"):
                self.select("documents", drained=True)
            path.write_text(original)
        (self.site / "mlx_vlm/prompt_utils.py").write_text("raise ImportError('private')")
        with self.assertRaisesRegex(Refused, "imports"):
            self.select("documents", drained=True)
        self.assertNotIn("private", self.journal.log.read_text())
        self.assertFalse(self.host.changes)

    def test_copied_environment_cannot_fall_back_to_another_activation(self):
        self.host.jobs["ollama"] = 41
        (self.venv / "bin/activate").write_text("VIRTUAL_ENV=/missing\n")
        with self.assertRaisesRegex(Refused, "activation"):
            self.select("documents", drained=True)
        self.assertFalse(self.host.changes)

    def test_reported_identity_is_required_and_independent_of_configuration(self):
        self.select("documents")
        good = json.loads(self.host.granite_health)
        report = self.report()["runtimes"]["granite"]
        self.assertTrue(report["identity_matches"])
        self.assertTrue(report["configuration_matches"])
        for key in ("model", "revision", "mlx_vlm"):
            for value in (None, "other"):
                payload = good.copy()
                if value is None:
                    del payload[key]
                else:
                    payload[key] = value
                self.host.granite_health = json.dumps(payload)
                with self.subTest(key=key, value=value):
                    result = self.report()
                    self.assertFalse(result["healthy"])
                    self.assertEqual(result["active_mode"], "documents")
                    obs = result["runtimes"]["granite"]
                    self.assertFalse(obs["identity_matches"])
                    self.assertEqual(obs["observed_" + key], value)
                    self.assertEqual(obs["configured_" + key], good[key])
        for extra in ({"model_id": "other"}, {"model_revision": "wrong"}, {"ready": False}):
            self.host.granite_health = json.dumps({**good, **extra})
            self.assertFalse(self.report()["healthy"])
        self.host.granite_health = '{"model":"other",' + json.dumps(good)[1:]
        self.assertFalse(self.report()["healthy"])
        self.host.granite_health = json.dumps(good)
        (self.granite / "model.json").write_text(json.dumps({**self.info, "path": "/elsewhere"}))
        report = self.report()["runtimes"]["granite"]
        self.assertTrue(report["identity_matches"])
        self.assertFalse(report["configuration_matches"])
        self.assertFalse(report["healthy"])

    def test_wrong_revision_cannot_finish_startup(self):
        self.host.granite_health = self.host.granite_health.replace(granite.REVISION, "old")
        with self.assertRaisesRegex(Refused, "identity"):
            self.select("documents", timeout=10)
        self.assertEqual(self.report()["last_transition_result"], "failed")
        self.assertEqual(self.host.changes, [("bootstrap", "granite"), ("kickstart", "granite")])

    def test_dormant_stale_job_is_never_kickstarted_on_failed_refresh(self):
        for failure in ("bootout", "bootstrap"):
            self.host.jobs["granite"] = None
            self.host.failure = failure
            self.assertIn("remove dormant", self.select("documents", dry_run=True))
            self.assertFalse(self.host.changes)
            with self.assertRaises(Refused):
                self.select("documents")
            self.assertNotIn(("kickstart", "granite"), self.host.changes)
            self.host.changes.clear()

    def test_plist_drift_during_reregistration_blocks_start(self):
        self.host.jobs["ollama"] = None
        change = self.mac.change

        def drift(action, name, deadline):
            change(action, name, deadline)
            if action == "bootout":
                self.path.write_bytes(b"edited")

        with patch.object(self.mac, "change", drift), self.assertRaisesRegex(Refused, "changed"):
            self.select("coding")
        self.assertEqual(self.host.changes, [("bootout", "ollama")])

    def test_page_timeout_retains_owner_and_never_restarts(self):
        self.select("documents")
        mutations = self.host.changes.copy()
        self.host.timeout = True
        report = self.report()
        self.assertEqual(report["active_mode"], "documents")
        self.assertEqual(report["observed_mode"], "unhealthy")
        self.assertFalse(report["healthy"])
        runtime = report["runtimes"]["granite"]
        self.assertTrue(runtime["active"] and runtime["ownership_verified"])
        self.assertEqual(runtime["endpoint"], "unavailable")
        self.assertIsNone(runtime["observed_revision"])
        self.assertEqual(self.cli("health")[0], 1)
        for drained in (True, False):
            with self.assertRaisesRegex(Refused, "readiness"):
                self.select("documents", drained=drained)
        with self.assertRaisesRegex(Refused, "--drained"):
            self.select("coding")
        self.assertEqual(self.host.changes, mutations)
        self.host.timeout = False
        self.assertTrue(self.report()["healthy"])
        self.select("documents")
        self.assertEqual(self.host.changes, mutations)

    def test_tcp_timeout_is_not_shutdown_evidence(self):
        self.select("documents")
        self.host.changes.clear()
        connected = self.host.connect

        def timeout(address, timeout):
            if address[1] == 8095:
                raise TimeoutError
            return connected(address, timeout)

        with patch.object(macos.socket, "create_connection", timeout):
            self.assertEqual(self.report()["active_mode"], "documents")
            with self.assertRaisesRegex(Refused, "unknown"):
                self.select("coding", drained=True)
        self.assertEqual(self.host.changes, [("bootout", "granite")])

    def test_granite_requires_positive_health(self):
        self.host.jobs["granite"] = 51
        for response in ("{}", "oops", '{"ready":false}', '{"ok":true,"revision":"other"}',
                         '{"model":"wrong","status":"ready"}'):
            self.host.granite_health = response
            self.assertEqual(self.report()["observed_mode"], "unhealthy")
        self.host.granite_health = "ok"
        self.assertEqual(self.report()["observed_mode"], "unhealthy")

    def test_startup_error_no_fallback(self):
        self.host.jobs["granite"] = 51
        self.host.failure = "kickstart"
        with self.assertRaises(Refused):
            self.select("coding", drained=True)
        self.assertEqual(self.host.jobs, {"ollama": None})
        report = self.report()
        self.assertEqual(report["last_transition_result"], "failed")
        self.assertEqual(report["observed_mode"], "standby")

    def test_timeout_does_not_restart_the_active_runtime(self):
        self.host.unhealthy.add("granite")
        with self.assertRaisesRegex(Refused, "readiness timeout"):
            self.select("documents", timeout=0.1)
        self.assertEqual(self.report()["observed_mode"], "unhealthy")
        self.assertEqual(self.cli("health")[0], 1)
        with self.assertRaisesRegex(Refused, "readiness"):
            self.select("documents", drained=True)
        self.select("standby", drained=True)
        self.assertEqual(self.host.jobs, {})

    def test_interruption_and_recovery(self):
        with patch.object(self.mac, "change", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.select("documents")
        self.assertEqual(self.report()["transition_state"], "interrupted")
        with self.assertRaisesRegex(Refused, "--recover"):
            self.select("standby")
        self.select("standby", recover=True)
        self.assertTrue(self.report()["healthy"])

    def test_unmanaged_and_both_active(self):
        self.host.jobs["ollama"] = 41
        for cmd in ("python /local/serve_granite.py", "/usr/bin/ollama runner", "ollama serve"):
            self.host.extra[88] = (1, cmd)
            with self.assertRaises(Refused):
                self.select("standby", drained=True)
        self.host.extra.clear()
        self.host.jobs["granite"] = 51
        self.assertEqual(self.report()["observed_mode"], "inconsistent")
        with self.assertRaises(Refused):
            self.select("coding", drained=True)
        self.assertFalse(self.host.changes)

    def test_missing_and_modified_agent(self):
        self.host.jobs["ollama"] = 41
        path = self.layout.agents["granite"]
        path.unlink()
        with self.assertRaisesRegex(Refused, "missing"):
            self.select("documents", drained=True)
        path.write_bytes(b"edited")
        with self.assertRaisesRegex(Refused, "changed"):
            self.select("documents", drained=True)
        self.assertFalse(self.host.changes)

    def test_unknown_domain_or_port(self):
        self.host.domain = False
        self.assertEqual(self.report()["observed_mode"], "unknown")
        with self.assertRaises(Refused):
            self.select("coding")
        self.host.domain = True
        with patch.object(macos.socket, "create_connection", side_effect=TimeoutError):
            with self.assertRaisesRegex(Refused, "unknown"):
                self.select("coding")
        self.assertFalse(self.host.changes)

    def test_noninteractive_json_logs_and_health(self):
        self.assertEqual(self.cli("mode", "coding")[0], 0)
        code, stdout, stderr = self.cli("status", "--json")
        self.assertEqual((code, stderr), (0, ""))
        self.assertNotIn("private", stdout)
        data = json.loads(stdout)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["memory"]["pressure"], "normal")
        self.assertEqual(data["memory"]["swap_used_bytes"], 20 * 1024**2)
        self.assertEqual(data["runtimes"]["granite"]["configured_revision"], granite.REVISION)
        self.assertEqual(data["runtimes"]["ollama"]["loaded_models"], [{"name": "qwen4:coder64k"}])
        self.assertEqual(self.cli("health")[0], 0)
        for name in macos.RUNTIMES:
            self.assertEqual(self.cli("logs", name), (0, "log line\nlog line\n", ""))
        self.host.jobs.clear()
        self.assertEqual(self.cli("health")[0], 1)
        self.assertEqual(self.report()["observed_mode"], "standby")
        for path in [self.journal.path, self.journal.log]:
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_inactive_granite_damage_isolated_from_coding_and_standby(self):
        for path, replacement in ((self.granite / "runtime.json", b"{"),
                                  (self.granite / "lock.json", None),
                                  (self.snapshot / "model.safetensors", b"truncated")):
            with self.subTest(path=path):
                original = path.read_bytes()
                if replacement is None:
                    path.unlink()
                else:
                    path.write_bytes(replacement)
                with patch("granite.definition", side_effect=AssertionError("inactive package read")):
                    self.assertIn("start ollama", self.select("coding", dry_run=True))
                    self.select("coding")
                changes = self.host.changes.copy()
                self.select("coding")
                for dry_run in (True, False):
                    with self.assertRaises(Refused):
                        self.select("documents", drained=True, dry_run=dry_run)
                with self.assertRaisesRegex(Refused, "--drained"):
                    self.select("standby")
                code, out, _ = self.cli("status", "--json")
                self.assertEqual(code, 0)
                data = json.loads(out)
                self.assertTrue(data["controller_healthy"])
                self.assertTrue(data["active_runtime_healthy"])
                self.assertTrue(data["runtimes"]["ollama"]["healthy"])
                self.assertEqual(data["active_mode"], "coding")
                self.assertEqual(data["granite_packages"]["manifest"]["validation"], "failed")
                self.assertFalse(data["healthy"])
                self.assertEqual(self.cli("health")[0], 1)
                modes = data["mode_availability"]
                self.assertEqual(modes["coding"], dict(available=True, reason=None, requires_drain=False))
                self.assertEqual(modes["documents"], dict(available=False, reason="package_unavailable",
                                                         requires_drain=None))
                self.assertTrue(modes["standby"]["requires_drain"])
                self.assertEqual(self.host.changes, changes)
                self.select("standby", drained=True)
                idle = self.report()
                self.assertEqual(idle["active_mode"], "standby")
                self.assertIsNone(idle["active_runtime_healthy"])
                self.assertTrue(idle["controller_healthy"])
                self.assertFalse(idle["healthy"])
                self.assertFalse(self.host.jobs)
                path.write_bytes(original)

    def test_running_granite_with_invalid_manifest_can_drain_to_standby(self):
        self.select("documents")
        (self.granite / "runtime.json").unlink()
        report = self.report()
        self.assertTrue(report["controller_healthy"])
        self.assertEqual(report["active_mode"], "documents")
        self.assertFalse(report["active_runtime_healthy"])
        self.assertTrue(report["mode_availability"]["coding"]["requires_drain"])
        self.assertTrue(report["mode_availability"]["standby"]["requires_drain"])
        with self.assertRaisesRegex(Refused, "--drained"):
            self.select("standby", recover=True)
        self.select("standby", drained=True)
        self.assertEqual(self.host.changes[2:], [("bootout", "granite")])
        self.assertFalse(self.host.jobs)

    def test_explicit_coding_switch_with_missing_granite_lock_requires_release(self):
        self.host.jobs["granite"] = 51
        (self.granite / "lock.json").unlink()
        with self.assertRaisesRegex(Refused, "--drained"):
            self.select("coding")
        self.assertFalse(self.host.changes)
        self.select("coding", drained=True)
        self.assertEqual(self.host.changes, [("bootout", "granite"), ("bootstrap", "ollama"),
                                             ("kickstart", "ollama")])

    def test_damaged_package_never_bypasses_service_or_journal_guards(self):
        (self.granite / "runtime.json").unlink()
        self.host.jobs["granite"] = 51

        def blocked():
            report = self.report()
            self.assertFalse(report["controller_healthy"])
            for mode, details in report["mode_availability"].items():
                self.assertEqual(details["reason"], "controller_blocked")
                self.assertFalse(details["available"])
                with self.assertRaises(Refused):
                    self.select(mode, drained=True, recover=True)
            self.assertFalse(self.host.changes)

        with self.layout.lock():
            blocked()
        self.layout.pending.write_bytes(b"interrupted")
        blocked()
        self.layout.pending.unlink()
        for agent in self.layout.agents.values():
            original = agent.read_bytes()
            agent.write_bytes(b"edited")
            blocked()
            agent.write_bytes(original)
        self.host.endpoints["granite"] = 98
        blocked()
        self.host.endpoints.clear()
        with patch.object(macos, "listeners", side_effect=Refused("unknown listeners")):
            blocked()
        self.host.extra[90] = (1, "renamed child")
        self.journal.record("standby", "failed", "release unverified", [90])
        blocked()
        self.host.extra.clear()
        self.journal.record("coding")
        self.assertFalse(self.report()["controller_healthy"])
        with self.assertRaisesRegex(Refused, "--recover"):
            self.select("standby", drained=True)
        self.select("standby", drained=True, recover=True)
        self.assertEqual(self.host.changes, [("bootout", "granite")])

    def test_damaged_package_does_not_hide_unreleased_child(self):
        self.host.jobs["granite"] = 51
        (self.granite / "runtime.json").unlink()
        self.host.extra[91] = (51, "granite child")
        change = self.mac.change

        def detach(action, name, deadline):
            change(action, name, deadline)
            self.host.extra[91] = (1, "renamed child")

        with patch.object(self.mac, "change", detach), patch.object(ctl, "STOP_TIMEOUT", 0.1):
            with self.assertRaisesRegex(Refused, "fully stop"):
                self.select("coding", drained=True)
        self.assertIn(91, self.report()["release_pids"])
        with self.assertRaisesRegex(Refused, "PIDs"):
            self.select("coding", recover=True)
        self.assertEqual(self.host.changes, [("bootout", "granite")])

    def test_damaged_package_does_not_hide_detachment_during_preflight(self):
        self.host.jobs["granite"] = 51
        (self.granite / "runtime.json").unlink()
        self.host.extra[92] = (51, "child")

        def detach(job):
            macos.validate_runtime(job)
            self.host.extra[92] = (1, "renamed child")

        with patch.object(ctl, "validate_runtime", detach), self.assertRaisesRegex(Refused, "detached"):
            self.select("coding", drained=True)
        self.assertIn(92, self.report()["release_pids"])
        with self.assertRaisesRegex(Refused, "PIDs"):
            self.select("coding", drained=True, recover=True)
        self.assertFalse(self.host.changes)

    def test_granite_asset_drift_after_registration_prevents_kickstart(self):
        change = self.mac.change

        def drift(action, name, deadline):
            change(action, name, deadline)
            if action == "bootstrap":
                (self.snapshot / "config.json").unlink()

        with patch.object(self.mac, "change", drift), self.assertRaisesRegex(Refused, "package"):
            self.select("documents")
        self.assertEqual(self.host.changes, [("bootstrap", "granite")])

    def test_availability_reports_disabled_or_missing_executable_and_unready_owner(self):
        self.select("standby")
        with patch("granite.check_environment", side_effect=AssertionError("imports from status")):
            self.assertTrue(all(v["available"] for v in self.report()["mode_availability"].values()))
        self.host.disabled = '"name.tkcs.ollama" => disabled'
        self.assertEqual(self.report()["mode_availability"]["coding"]["reason"], "start_check_failed")
        self.host.disabled = ""
        (self.home / "ollama").chmod(0o600)
        self.assertFalse(self.report()["mode_availability"]["coding"]["available"])
        self.select("documents")
        self.host.timeout = True
        report = self.report()
        self.assertTrue(report["controller_healthy"])
        self.assertFalse(report["active_runtime_healthy"])
        self.assertEqual(report["mode_availability"]["documents"]["reason"], "runtime_unready")
        self.assertTrue(report["mode_availability"]["standby"]["requires_drain"])
        self.assertEqual(report["granite_packages"]["manifest"]["validation"], "static_checks_passed")

    def test_strict_cli(self):
        for args in [("mode", "coding;id"), ("mode", "coding", "--dr"),
                     ("logs", "/tmp/file"), ("mode", "coding", "--timeout", "0")]:
            with self.assertRaises(SystemExit) as exc:
                self.cli(*args)
            self.assertEqual(exc.exception.code, 2)
        self.assertFalse(self.host.changes)


class Deployment(Fixture):
    def test_preinstall_check_needs_no_bootout_or_installation(self):
        self.host.jobs["ollama"] = 41
        site = self.home / "site.json"
        macos.write_file(site, json.dumps(self.settings).encode())
        args = ["deploy.py", "check-granite", "--granite-dir", str(self.granite),
                "--site", str(site)]
        with patch.object(deploy, "worker_home", return_value=self.home), patch.object(sys, "argv", args):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(deploy.main(), 0)
            (self.snapshot / "processor_config.json").unlink()
            with redirect_stderr(io.StringIO()):
                self.assertEqual(deploy.main(), 1)
        self.assertFalse(self.layout.current.exists())
        self.assertFalse(self.layout.agents["granite"].exists())
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertFalse(self.host.changes)

    def test_worker_settings_and_log_convention(self):
        logs = self.home / "Library/Logs/tkcs-code"
        logs.mkdir(parents=True, mode=0o700)
        original = plistlib.loads(self.original)
        original.update(KeepAlive=True, StandardOutPath=str(logs / "ollama.out.log"),
                        StandardErrorPath=str(logs / "ollama.err.log"), EnvironmentVariables={
                            "HOME": str(self.home), "OLLAMA_CONTEXT_LENGTH": "65536",
                            "OLLAMA_FLASH_ATTENTION": "1", "OLLAMA_HOST": "192.0.2.10:11434",
                            "OLLAMA_KEEP_ALIVE": "-1", "OLLAMA_KV_CACHE_TYPE": "q8_0",
                            "OLLAMA_MAX_LOADED_MODELS": "1", "OLLAMA_NO_CLOUD": "1",
                            "OLLAMA_NUM_PARALLEL": "1",
                        })
        self.path.write_bytes(plistlib.dumps(original))
        self.install()
        self.assertEqual(self.layout.plist("ollama"), dict(original, KeepAlive=False, RunAtLoad=False))
        granite = self.layout.plist("granite")
        self.assertEqual(granite["StandardOutPath"], str(logs / "granite.out.log"))
        self.assertEqual(granite["StandardErrorPath"], str(logs / "granite.err.log"))

    def test_install_repeat_restore(self):
        self.install()
        self.install()
        granite_path = self.home / "Library/LaunchAgents/name.tkcs.granite.plist"
        self.assertEqual(granite_path.parent, self.path.parent)
        self.assertTrue(granite_path.is_file())
        self.assertFalse((self.layout.current / granite_path.name).exists())
        job = self.layout.plist("ollama")
        expected = plistlib.loads(self.original)
        expected.update(KeepAlive=False, RunAtLoad=False)
        self.assertEqual(job, expected)
        granite = self.layout.plist("granite")
        self.assertEqual(granite["WorkingDirectory"], str(self.granite))
        self.assertEqual(granite["EnvironmentVariables"]["HF_HUB_OFFLINE"], "1")
        self.assertFalse(granite["KeepAlive"] or granite["RunAtLoad"])
        cli = self.layout.current / "tkcs-inferencectl"
        proc = subprocess.run([cli, "--help"], cwd="/", stdin=subprocess.DEVNULL,
                              capture_output=True, env={}, check=True)
        self.assertIn(b"status", proc.stdout)
        deploy.uninstall(self.mac)
        deploy.uninstall(self.mac)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o644)
        self.assertFalse(cli.exists())
        self.assertFalse(granite_path.exists())
        archived, = self.layout.root.glob("rollback-*/name.tkcs.granite.plist")
        self.assertEqual(plistlib.loads(archived.read_bytes()), granite)
        self.assertFalse(self.host.changes)

    def test_install_refuses_unmanaged_server_and_missing_cache(self):
        self.host.extra[92] = (1, "python serve_granite.py")
        with self.assertRaisesRegex(Refused, "maintenance"):
            self.install()
        self.host.extra.clear()
        (self.snapshot / "model.safetensors").unlink()
        with self.assertRaisesRegex(Refused, "cache"):
            self.install()
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertFalse(self.host.changes)

    def test_refuse_launch_triggers_and_competing_agent(self):
        original = plistlib.loads(self.original)
        original["StartCalendarInterval"] = {}
        self.path.write_bytes(plistlib.dumps(original))
        with self.assertRaisesRegex(Refused, "triggers"):
            self.install()
        self.path.write_bytes(self.original)
        self.path.with_name("name.tkcs.granite.plist").touch()
        with self.assertRaisesRegex(Refused, "competing"):
            self.install()
        self.assertFalse(self.layout.current.exists())

    def test_modified_granite_is_never_overwritten_or_retired(self):
        self.install()
        granite = self.layout.agents["granite"]
        granite.write_bytes(b"operator edits")
        managed = self.path.read_bytes()
        with self.assertRaisesRegex(Refused, "changed"):
            self.install()
        with self.assertRaisesRegex(Refused, "changed"):
            deploy.uninstall(self.mac)
        self.assertEqual(granite.read_bytes(), b"operator edits")
        self.assertEqual(self.path.read_bytes(), managed)

    def test_prior_layout_rollback_does_not_claim_an_unrelated_agent(self):
        self.install()
        current = self.layout.current
        granite = self.layout.agents["granite"]
        granite.rename(current / granite.name)
        manifest = json.loads((current / "manifest.json").read_bytes())
        del manifest["granite_path"]
        (current / "manifest.json").write_text(json.dumps(manifest))
        granite.write_bytes(b"separately installed")
        deploy.uninstall(self.mac)
        self.assertEqual(granite.read_bytes(), b"separately installed")
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_interrupted_install_can_resume(self):
        def interrupt(path, *args, **kwargs):
            if path == self.path:
                raise InterruptedError
            return macos.write_file(path, *args, **kwargs)

        with patch.object(deploy, "write_file", interrupt):
            with self.assertRaises(InterruptedError):
                self.install()
        self.assertTrue(self.layout.agents["granite"].is_file())
        self.assertEqual(self.path.read_bytes(), self.original)
        self.install()
        self.assertFalse(self.layout.plist("ollama")["RunAtLoad"])
        self.assertEqual((self.layout.current / "original.plist").read_bytes(), self.original)

    def test_rollback_refuses_active_or_drifted(self):
        self.install()
        self.host.jobs["granite"] = 51
        with self.assertRaisesRegex(Refused, "maintenance"):
            deploy.uninstall(self.mac)
        self.host.jobs.clear()
        self.path.write_bytes(b"operator edits")
        with self.assertRaisesRegex(Refused, "changed"):
            deploy.uninstall(self.mac)
        self.assertEqual(self.path.read_bytes(), b"operator edits")
        self.assertFalse(self.host.changes)
