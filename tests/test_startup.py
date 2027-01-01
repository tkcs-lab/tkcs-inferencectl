"""One authorized kickstart, with deterministic time and real discovery logic."""

import json
import subprocess
import unittest
from unittest.mock import patch

import controller as ctl
import macos
from macos import Refused
from tests.test_controller import Fixture


class Startup(Fixture):
    def setUp(self):
        super().setUp()
        self.install()
        self.host.jobs["ollama"] = 41
        self.journal = ctl.Journal(self.layout)
        self.elapsed = 0
        for module in (ctl, macos):
            clock = patch.object(module, "time", self)
            clock.start()
            self.addCleanup(clock.stop)

    def monotonic(self):
        return self.elapsed

    def sleep(self, seconds):
        self.elapsed += seconds

    def start_documents(self, timeout=300):
        return ctl.transition(self.mac, "documents", drained=True, timeout=timeout)

    def defer_process(self):
        change = self.mac.change

        def delayed(action, name, deadline):
            change(action, name, deadline)
            if action == "kickstart":
                self.host.jobs[name] = None  # still registered, no visible PID

        return patch.object(self.mac, "change", delayed)

    def test_acquire_after_registration_and_pre_exec_samples(self):
        def advance(seconds):
            self.elapsed += seconds
            if self.elapsed == 0.5:
                # launchd reports a PID before ps identifies the service.
                self.host.jobs["granite"] = 51
                self.host.extra[51] = (1, "/usr/libexec/xpcproxy name.tkcs.granite")
                self.host.extra[52] = (1, "unrelated")
                self.host.endpoints["granite"] = None
            elif self.elapsed == 1:
                self.host.extra.clear()
                self.host.endpoints.clear()

        with self.defer_process(), patch.object(self, "sleep", advance):
            self.assertEqual(self.start_documents(timeout=2), "documents verified")
        self.assertEqual(self.elapsed, 1)
        self.assertEqual(self.host.changes, [("bootout", "ollama"), ("bootstrap", "granite"),
                                             ("kickstart", "granite")])

    def test_acquisition_expires_without_another_start(self):
        with self.defer_process(), self.assertRaisesRegex(Refused, "granite readiness timeout"):
            self.start_documents(timeout=1.25)
        self.assertEqual(self.elapsed, 1.25)
        self.assertEqual(self.host.changes.count(("kickstart", "granite")), 1)
        self.assertEqual(self.journal.read(True)["last_transition_result"], "failed")

    def test_acquisition_consumes_readiness_budget(self):
        self.host.unhealthy.add("granite")

        def advance(seconds):
            self.elapsed += seconds
            self.host.jobs["granite"] = 51

        with self.defer_process(), patch.object(self, "sleep", advance), \
                self.assertRaisesRegex(Refused, "granite readiness timeout"):
            self.start_documents(timeout=1.25)
        self.assertEqual(self.elapsed, 1.25)

    def test_lost_registration_during_acquisition(self):
        with self.defer_process():
            self.assert_poll_refused("cannot safely acquire", lambda: self.host.jobs.pop("granite"))

    def test_conflict_during_acquisition(self):
        with self.defer_process():
            self.assert_poll_refused("another runtime", lambda: self.host.jobs.update(ollama=41))

    def test_released_job_reregistered_during_acquisition(self):
        with self.defer_process():
            self.assert_poll_refused("another runtime", lambda: self.host.jobs.update(ollama=None))

    def test_foreign_listener_during_acquisition(self):
        with self.defer_process():
            self.assert_poll_refused("unmanaged", lambda: self.host.endpoints.update(granite=99))

    def test_unidentified_launchd_process_with_listener(self):
        def listen():
            self.host.jobs["granite"] = 51
            self.host.extra.update({51: (1, "other"), 52: (51, "other")})

        with self.defer_process():
            self.assert_poll_refused("cannot safely acquire", listen)

    def test_unknown_endpoint_during_acquisition(self):
        def connect(address, timeout):
            if self.elapsed and address[1] == self.settings["granite"]["port"]:
                raise TimeoutError
            return self.host.connect(address, timeout)

        with self.defer_process(), patch.object(macos.socket, "create_connection", connect):
            self.assert_poll_refused("granite endpoint state unknown")

    def test_configuration_drift_before_first_pid(self):
        with self.defer_process():
            self.assert_poll_refused("configuration", lambda: (self.granite / "model.json").write_text("{}"))

    def test_lost_process_identity_cannot_reenter_acquisition(self):
        def lose_identity():
            self.host.extra.update({51: (1, "other"), 52: (51, "other")})
            self.host.endpoints["granite"] = None

        self.assert_poll_refused("ownership changed", lose_identity)

    def test_listener_appears_during_connect_timeout(self):
        self.host.endpoints["granite"] = None
        samples = []

        def connect(address, timeout):
            if address[1] == self.settings["granite"]["port"] and self.host.jobs.get("granite"):
                samples.append(self.elapsed)
                if len(samples) == 2:
                    # lsof found no socket. The listener appears during the TCP probe.
                    self.host.endpoints["granite"] = 52
                    self.elapsed += timeout
                    raise TimeoutError
                self.host.timeout = len(samples) == 3  # owned listener, curl timeout
            return self.host.connect(address, timeout)

        with patch.object(macos.socket, "create_connection", connect):
            self.assertEqual(self.start_documents(), "documents verified")
        self.assertEqual(samples, [0, 0.5, 2, 2.5])
        self.assertEqual(self.host.changes, [("bootout", "ollama"), ("bootstrap", "granite"),
                                             ("kickstart", "granite")])
        self.assertTrue(ctl.status(self.mac)["healthy"])

    def test_ready_response_without_listener_requires_another_sample(self):
        self.host.endpoints["granite"] = None

        def connect(address, timeout):
            if address[1] == self.settings["granite"]["port"] and self.host.jobs.get("granite"):
                self.host.endpoints["granite"] = 52
            return self.host.connect(address, timeout)

        with patch.object(macos.socket, "create_connection", connect):
            self.start_documents()
        self.assertEqual(self.elapsed, 0.5)

    def test_unverified_until_deadline_then_explicit_reconciliation(self):
        self.host.endpoints["granite"] = None
        budgets = []

        def connect(address, timeout):
            if address[1] == self.settings["granite"]["port"] and self.host.jobs.get("granite"):
                budgets.append(timeout)
                raise TimeoutError
            return self.host.connect(address, timeout)

        with patch.object(macos.socket, "create_connection", connect):
            with self.assertRaisesRegex(Refused, "granite readiness timeout"):
                self.start_documents(timeout=1.25)
            self.assertEqual(self.elapsed, 1.25)
            self.assertEqual(budgets, [1, 0.75, 0.25])
            # Outside startup the very same observation still blocks decisions.
            self.assertEqual(ctl.status(self.mac)["active_mode"], "unknown")
            with self.assertRaisesRegex(Refused, "granite endpoint state unknown"):
                ctl.transition(self.mac, "documents", dry_run=True)

        changes = self.host.changes.copy()
        pid = self.host.jobs["granite"]
        before = self.journal.log.read_bytes()
        self.host.endpoints.clear()
        report = ctl.status(self.mac)
        self.assertEqual((report["schema_version"], report["controller_version"]), (1, "18.2e"))
        for key in ("requested_mode", "active_mode", "observed_mode"):
            self.assertEqual(report[key], "documents")
        self.assertTrue(report["controller_healthy"] and report["active_runtime_healthy"])
        self.assertFalse(report["healthy"])
        self.assertEqual(report["last_transition_result"], "failed")
        self.assertEqual(report["error"], "granite readiness timeout")
        self.assertEqual(ctl.transition(self.mac, "documents", dry_run=True), "record documents")
        self.assertEqual(self.journal.log.read_bytes(), before)
        self.assertEqual(ctl.transition(self.mac, "documents"), "documents verified")
        report = ctl.status(self.mac)
        self.assertTrue(report["healthy"])
        self.assertEqual(report["runtimes"]["granite"]["pid"], pid)
        self.assertEqual(self.host.changes, changes)
        self.assertTrue(self.journal.log.read_bytes().startswith(before))
        entries = [json.loads(line) for line in self.journal.log.read_text().splitlines()]
        self.assertEqual([e["event"] for e in entries], ["started", "failed", "started", "success"])
        self.assertEqual(entries[1]["error"], "granite readiness timeout")

    def test_late_healthy_observation_cannot_succeed(self):
        def run(argv, *args, **kwargs):
            if argv[-1].endswith("/healthz"):
                self.elapsed += 1
            return self.host.run(argv, *args, **kwargs)

        with patch.object(macos, "run", run), self.assertRaisesRegex(Refused, "readiness timeout"):
            self.start_documents(timeout=1)
        self.assertEqual(self.journal.read(True)["last_transition_result"], "failed")

    def assert_poll_refused(self, reason, change=None):
        self.host.unhealthy.add("granite")

        def first_poll(seconds):
            self.elapsed += seconds
            self.assertEqual(self.elapsed, 0.5, "unexpected retry after safety violation")
            self.host.unhealthy.clear()
            if change:
                change()

        with patch.object(self, "sleep", first_poll), self.assertRaisesRegex(Refused, reason):
            self.start_documents(timeout=3)
        self.assertEqual(self.elapsed, 0.5)
        self.assertEqual(self.host.changes, [("bootout", "ollama"), ("bootstrap", "granite"),
                                             ("kickstart", "granite")])
        self.assertEqual(self.journal.read(True)["last_transition_result"], "failed")

    def test_exit(self):
        self.assert_poll_refused("exited", lambda: self.host.jobs.update(granite=None))

    def test_replacement_job_cannot_finish_the_original_start(self):
        processes = self.host.processes

        def replace():
            self.host.jobs["granite"] = 53
            self.host.endpoints["granite"] = 53

        def table():
            result = processes()
            if self.elapsed:
                del result[51], result[52]
                result[53] = (1, "python serve_granite.py")
            return result

        with patch.object(self.host, "processes", table):
            self.assert_poll_refused("ownership changed", replace)

    def test_foreign_listener(self):
        self.assert_poll_refused("unmanaged", lambda: self.host.endpoints.update(granite=99))

    def test_unmanaged_process(self):
        self.assert_poll_refused("unmanaged", lambda: self.host.extra.update({91: (1, "serve_granite.py")}))

    def test_outgoing_reappears(self):
        self.assert_poll_refused("another runtime", lambda: self.host.jobs.update(ollama=41))

    def test_configuration_drift(self):
        self.assert_poll_refused("configuration", lambda: (self.granite / "model.json").write_text("{}"))

    def test_bad_identity_during_listener_race(self):
        def race():
            self.host.endpoints["granite"] = None
            self.host.granite_health = '{"status":"ok","model":"other"}'

        def connect(address, timeout):
            if self.elapsed and address[1] == self.settings["granite"]["port"]:
                self.host.endpoints["granite"] = 52
            return self.host.connect(address, timeout)

        with patch.object(macos.socket, "create_connection", connect):
            self.assert_poll_refused("identity", race)

    def test_wrong_address(self):
        def run(argv, *args, **kwargs):
            result = self.host.run(argv, *args, **kwargs)
            if self.elapsed and argv[0].endswith("/lsof"):
                result.stdout = result.stdout.replace(self.settings["granite"]["bind"], "*")
            return result

        with patch.object(macos, "run", run):
            self.assert_poll_refused("unexpected or ambiguous listening socket")

    def test_listener_inspection_failure(self):
        inspect = macos.listeners

        def listeners(ep, deadline, pid=None):
            if self.elapsed and ep == self.settings["granite"]:
                raise Refused("lsof unavailable or timed out")
            return inspect(ep, deadline, pid)

        with patch.object(macos, "listeners", listeners):
            self.assert_poll_refused("lsof unavailable")

    def test_unknown_target_cannot_hide_process_inspection_failure(self):
        processes = macos.processes

        def inspect(deadline):
            if self.elapsed:
                raise Refused("incomplete process list")
            return processes(deadline)

        def connect(address, timeout):
            if self.elapsed and address[1] == self.settings["granite"]["port"]:
                raise TimeoutError
            return self.host.connect(address, timeout)

        with patch.object(macos, "processes", inspect), patch.object(macos.socket, "create_connection", connect):
            self.assert_poll_refused("incomplete process list", lambda: self.host.endpoints.update(granite=None))

    def test_unknown_outgoing_endpoint(self):
        def connect(address, timeout):
            if self.elapsed and address[1] == self.settings["ollama"]["port"]:
                raise TimeoutError
            return self.host.connect(address, timeout)

        with patch.object(macos.socket, "create_connection", connect):
            self.assert_poll_refused("ollama endpoint state unknown")


class ProbeBudget(unittest.TestCase):
    def test_tcp_and_curl_share_remaining_budget(self):
        ep = dict(probe="127.0.0.1", port=12345)
        with patch.object(macos, "time") as clock, patch.object(macos.socket, "create_connection") as tcp, \
                patch.object(subprocess, "run") as run:
            clock.monotonic.side_effect = [10, 10.25, 10.5]
            run.return_value = subprocess.CompletedProcess([], 28, "", "")
            self.assertEqual(macos.probe("granite", ep, 10.5, None), ("unavailable", {}))
            tcp.assert_called_once_with(("127.0.0.1", 12345), timeout=0.5)
            self.assertEqual(run.call_args.kwargs["timeout"], 0.25)
            with self.assertRaisesRegex(Refused, "timed out"):
                macos.probe("granite", ep, 10.5, None)
            self.assertEqual(tcp.call_count, 1)
