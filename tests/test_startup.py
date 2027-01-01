"""One authorized kickstart, with deterministic time and real discovery logic."""

import json
import os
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

    def start_coding(self, timeout=3):
        self.host.jobs.clear()
        return ctl.transition(self.mac, "coding", timeout=timeout)

    def test_ollama_created_between_launchctl_and_ps(self):
        def run(argv, *args, **kwargs):
            result = self.host.run(argv, *args, **kwargs)
            if (argv[1] == "print" and argv[-1].endswith(".ollama")
                    and self.host.changes[-1:] == [("kickstart", "ollama")]):
                self.host.jobs["ollama"] = 41
            return result

        with self.defer_process(), patch.object(macos, "run", run):
            self.assertEqual(self.start_coding(), "coding verified")
        self.assertEqual(self.elapsed, 0.5)
        self.assertEqual(self.host.changes, [("bootstrap", "ollama"), ("kickstart", "ollama")])

    def test_ollama_exec_and_http_ready_after_ps(self):
        self.check_exec_after_ps("running")

    def test_hypothetical_mixed_time_xpcproxy_then_ready(self):
        # Hypothetical interleaving. The native capture did not record commands
        # or a successful HTTP response during the initial proxy observation.
        self.check_exec_after_ps("xpcproxy")

    def check_exec_after_ps(self, opening_state):
        port_query = f"-iTCP:{self.settings['ollama']['port']}"
        events = []
        deadlines = set()

        def run(argv, deadline=None, **kwargs):
            result = self.host.run(argv, deadline, **kwargs)
            if not self.host.jobs.get("ollama"):
                return result
            deadlines.add(deadline)
            if argv[1] == "kickstart":
                self.host.extra.update({41: (1, "xpcproxy"), 42: (41, "other")})
                self.host.uids[41] = os.getuid() + 1
                self.host.endpoints["ollama"] = None
            elif argv[1] == "print" and argv[-1].endswith(".ollama"):
                if not events:
                    result.stdout = result.stdout.replace("state = running", "state = " + opening_state)
                events.append(result.stdout.split("state = ")[1].splitlines()[0])
            elif argv[0] == "/bin/ps":
                if "xpcproxy" in result.stdout:
                    events.append("proxy")
                    # ps already captured the old image. Exec and bind before lsof.
                    self.host.extra.clear()
                    self.host.uids.clear()
                    self.host.endpoints.clear()
                else:
                    self.assertIn(f"41 1 {os.getuid()} ", result.stdout)
                    self.assertIn("ollama serve", result.stdout)
                    events.append("server")
            elif argv[0] == "/usr/sbin/lsof" and argv[3] == port_query:
                self.assertTrue(result.stdout.startswith("p41\n"))
                events.append("listener")
            elif argv[-1].endswith("/api/ps"):
                self.assertTrue(result.stdout.endswith("\n200"))
                events.append(("HTTP", self.elapsed))
            return result

        with patch.object(macos, "run", run):
            self.assertEqual(self.start_coding(timeout=1), "coding verified")
        self.assertEqual(events, [
            opening_state, "proxy", "listener", ("HTTP", 0), "listener", "server", "running",
            "running", "server", "listener", ("HTTP", 0.5), "listener", "server", "running",
        ])
        self.assertEqual(deadlines, {1})
        self.assertEqual(self.host.changes, [("bootstrap", "ollama"), ("kickstart", "ollama")])
        self.assertEqual([json.loads(line)["event"] for line in self.journal.log.read_text().splitlines()],
                         ["started", "success"])

    def test_unknown_state_around_ready_endpoint_expires_without_restart(self):
        def run(argv, *args, **kwargs):
            result = self.host.run(argv, *args, **kwargs)
            if argv[1] == "print" and self.host.jobs.get("ollama"):
                result.stdout = result.stdout.replace("state = running", "state = future state")
            return result

        with patch.object(macos, "run", run), self.assertRaisesRegex(Refused, "readiness timeout") as exc:
            self.start_coding(timeout=1.25)
        self.assertIn("state=future state", str(exc.exception))
        self.assertIn("endpoint=ready", str(exc.exception))
        self.assertEqual(self.elapsed, 1.25)
        self.assertEqual(self.host.changes, [("bootstrap", "ollama"), ("kickstart", "ollama")])

    def test_reregistration_during_http_invalidates_success(self):
        def run(argv, *args, **kwargs):
            result = self.host.run(argv, *args, **kwargs)
            if argv[-1].endswith("/healthz"):
                self.host.jobs["ollama"] = None
            return result

        with patch.object(macos, "run", run), self.assertRaisesRegex(Refused, "another runtime"):
            self.start_documents()
        self.assertEqual(self.elapsed, 0)

    def test_listener_after_empty_process_table_needs_fresh_probe(self):
        calls = []

        def run(argv, *args, **kwargs):
            result = self.host.run(argv, *args, **kwargs)
            if argv[0] == "/bin/ps" and self.host.changes[-1:] == [("kickstart", "ollama")]:
                self.host.jobs["ollama"] = 41
            if argv[-1].endswith("/api/ps"):
                calls.append(self.elapsed)
            return result

        with self.defer_process(), patch.object(macos, "run", run):
            self.assertEqual(self.start_coding(), "coding verified")
        self.assertEqual(calls, [0, 0.5])

    def test_persistent_listener_race_expires_at_original_deadline(self):
        probes = []
        deadlines = set()

        def run(argv, deadline=None, **kwargs):
            result = self.host.run(argv, deadline, **kwargs)
            if self.host.jobs.get("ollama"):
                deadlines.add(deadline)
                if argv[-1].endswith("/api/ps"):
                    probes.append(self.elapsed)
                    self.host.endpoints["ollama"] = None
            return result

        def advance(seconds):
            self.elapsed += seconds
            self.host.endpoints.clear()

        with patch.object(macos, "run", run), patch.object(self, "sleep", advance), \
                self.assertRaisesRegex(Refused, "readiness timeout") as caught:
            self.start_coding(timeout=1.25)
        self.assertEqual(probes, [0, 0.5, 1])
        self.assertEqual(deadlines, {1.25})
        self.assertEqual(self.elapsed, 1.25)
        self.assertEqual(self.host.changes, [("bootstrap", "ollama"), ("kickstart", "ollama")])
        message = str(caught.exception)
        for field in ("listener_pids changed", "phase=acquisition", "observation=inconsistent",
                      "state=running pid=41 owner=managed", "listeners=[41] endpoint=ready",
                      "listeners=[]", "elapsed=1.250s remaining=0.000s"):
            self.assertIn(field, message)
        for sensitive in ("private", "qwen4", "/local/bin", "--model"):
            self.assertNotIn(sensitive, message)
        self.assertEqual(self.journal.read(True)["error"], message)
        self.assertEqual(len(self.journal.log.read_text().splitlines()), 2)

    def test_conflict_during_ready_response(self):
        def run(argv, *args, **kwargs):
            result = self.host.run(argv, *args, **kwargs)
            if argv[-1].endswith("/api/ps"):
                self.host.jobs["granite"] = 51
            return result

        with patch.object(macos, "run", run), self.assertRaisesRegex(Refused, "another runtime"):
            self.start_coding()
        self.assertEqual(self.elapsed, 0)
        self.assertEqual(self.host.changes, [("bootstrap", "ollama"), ("kickstart", "ollama")])

    def test_foreign_listener_during_ready_response(self):
        def run(argv, *args, **kwargs):
            result = self.host.run(argv, *args, **kwargs)
            if argv[-1].endswith("/healthz"):
                self.host.endpoints["granite"] = 91
                self.host.extra[91] = (1, "other --secret")
            return result

        with patch.object(macos, "run", run), self.assertRaisesRegex(Refused, "unmanaged") as caught:
            self.start_documents()
        self.assertEqual(self.elapsed, 0)
        for field in ("observation=unsafe", "outgoing=ollama", "ollama(state=unloaded",
                      "owner=unattributed", "listeners=[91]"):
            self.assertIn(field, str(caught.exception))
        self.assertNotIn("secret", str(caught.exception))

    def test_same_pid_different_start_during_http(self):
        ready = False

        def run(argv, *args, **kwargs):
            nonlocal ready
            result = self.host.run(argv, *args, **kwargs)
            if argv[-1].endswith("/api/ps"):
                ready = True
            if ready and argv[0] == "/bin/ps":
                result.stdout = result.stdout.replace("12:00:00", "12:00:01")
            return result

        with patch.object(macos, "run", run), self.assertRaisesRegex(Refused, "ownership changed"):
            self.start_coding()
        self.assertEqual(self.elapsed, 0)

    def test_runner_cannot_replace_server_with_same_pid(self):
        def run(argv, *args, **kwargs):
            result = self.host.run(argv, *args, **kwargs)
            if argv[-1].endswith("/api/ps"):
                self.host.extra[41] = (1, "ollama runner")
            return result

        with patch.object(macos, "run", run), self.assertRaisesRegex(Refused, "ownership changed"):
            self.start_coding()
        self.assertEqual(self.elapsed, 0)

    def test_inspection_failure_in_closing_bracket(self):
        def run(argv, *args, **kwargs):
            result = self.host.run(argv, *args, **kwargs)
            if argv[-1].endswith("/healthz"):
                self.host.domain = False
            return result

        with patch.object(macos, "run", run), self.assertRaisesRegex(Refused, "cannot inspect") as caught:
            self.start_documents()
        self.assertEqual(self.elapsed, 0)
        self.assertIn("observation=unavailable", str(caught.exception))

    def test_reregistration_before_kickstart(self):
        def change(action, name, deadline):
            macos.Mac.change(self.mac, action, name, deadline)
            if action == "bootstrap":
                self.host.jobs["ollama"] = None

        with patch.object(self.mac, "change", change), self.assertRaisesRegex(Refused, "another runtime"):
            self.start_documents()
        self.assertEqual(self.host.changes, [("bootout", "ollama"), ("bootstrap", "granite")])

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

    def test_unknown_before_pid_then_ready(self):
        probes = []

        def connect(address, timeout):
            if (address[1] == self.settings["ollama"]["port"]
                    and self.host.changes[-1:] == [("kickstart", "ollama")]):
                probes.append(self.elapsed)
                if not self.host.jobs["ollama"]:
                    raise TimeoutError
            return self.host.connect(address, timeout)

        def advance(seconds):
            self.elapsed += seconds
            self.host.jobs["ollama"] = 41

        with self.defer_process(), patch.object(macos.socket, "create_connection", connect), \
                patch.object(self, "sleep", advance):
            self.assertEqual(self.start_coding(), "coding verified")
        self.assertEqual(probes, [0, 0.5])
        self.assertEqual(self.host.changes, [("bootstrap", "ollama"), ("kickstart", "ollama")])

    def test_unknown_endpoint_during_acquisition(self):
        budgets = []

        def connect(address, timeout):
            if (address[1] == self.settings["granite"]["port"]
                    and self.host.changes[-1:] == [("kickstart", "granite")]):
                budgets.append(timeout)
                raise TimeoutError
            return self.host.connect(address, timeout)

        with self.defer_process(), patch.object(macos.socket, "create_connection", connect), \
                self.assertRaisesRegex(Refused, "readiness timeout: granite endpoint state unknown") as caught:
            self.start_documents(timeout=1.25)
        self.assertEqual(self.elapsed, 1.25)
        self.assertEqual(budgets, [1, 0.75, 0.25])
        self.assertIn("phase=acquisition observation=unavailable", str(caught.exception))
        self.assertIn("endpoint=unknown", str(caught.exception))
        self.assertEqual(self.host.changes, [("bootout", "ollama"), ("bootstrap", "granite"),
                                             ("kickstart", "granite")])
        self.assertEqual(self.journal.read(True)["last_transition_result"], "failed")

    def test_unknown_before_pid_does_not_hide_reregistration(self):
        def connect(address, timeout):
            if (address[1] == self.settings["granite"]["port"]
                    and self.host.changes[-1:] == [("kickstart", "granite")]):
                self.host.jobs["ollama"] = None
                raise TimeoutError
            return self.host.connect(address, timeout)

        with self.defer_process(), patch.object(macos.socket, "create_connection", connect), \
                self.assertRaisesRegex(Refused, "another runtime"):
            self.start_documents()
        self.assertEqual(self.elapsed, 0)

    def test_closing_only_generation_does_not_pin_next_poll(self):
        # The first ps misses the process. The second sees it, but a later
        # sample lacks command recognition before either socket query finds it.
        self.host.endpoints["ollama"] = None

        def run(argv, *args, **kwargs):
            result = self.host.run(argv, *args, **kwargs)
            if argv[0] == "/bin/ps" and self.host.changes[-1:] == [("kickstart", "ollama")]:
                self.host.jobs["ollama"] = 41
                if self.elapsed == 0.5:
                    result.stdout = result.stdout.replace("/local/bin/ollama serve",
                                                          "/usr/libexec/xpcproxy name.tkcs.ollama")
                    result.stdout = result.stdout.replace("ollama runner", "other")
            return result

        def advance(seconds):
            self.elapsed += seconds
            if self.elapsed == 1:
                self.host.endpoints.clear()

        with self.defer_process(), patch.object(macos, "run", run), patch.object(self, "sleep", advance):
            self.assertEqual(self.start_coding(), "coding verified")
        self.assertEqual(self.elapsed, 1)
        self.assertEqual(self.host.changes.count(("kickstart", "ollama")), 1)

    def test_one_sided_listener_does_not_pin_child_on_confirmed_root(self):
        self.host.endpoints["granite"] = None

        def run(argv, *args, **kwargs):
            result = self.host.run(argv, *args, **kwargs)
            if self.elapsed == 0.5 and argv[-1].endswith("/healthz"):
                # The opening port query alone saw the child listening.
                self.host.endpoints["granite"] = None
            return result

        def advance(seconds):
            self.elapsed += seconds
            if self.elapsed == 0.5:
                self.host.endpoints.clear()
            elif self.elapsed == 1:
                # The foreground launcher has exec'd the adapter on the same PID.
                self.host.extra.update({51: (1, "python serve_granite.py"), 52: (1, "other")})
                self.host.endpoints["granite"] = 51

        with patch.object(macos, "run", run), patch.object(self, "sleep", advance):
            self.assertEqual(self.start_documents(timeout=2), "documents verified")
        self.assertEqual(self.elapsed, 1)
        self.assertEqual(self.host.changes.count(("kickstart", "granite")), 1)

    def test_confirmed_listener_replacement_is_fatal_on_same_root(self):
        def replace():
            self.host.extra[53] = (51, "python serve_granite.py")
            self.host.endpoints["granite"] = 53

        self.assert_poll_refused("listener ownership changed", replace)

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
        self.assertEqual((report["schema_version"], report["controller_version"]), (1, "18.2g"))
        for key in ("requested_mode", "active_mode", "observed_mode"):
            self.assertEqual(report[key], "documents")
        self.assertTrue(report["controller_healthy"] and report["active_runtime_healthy"])
        self.assertFalse(report["healthy"])
        self.assertEqual(report["last_transition_result"], "failed")
        self.assertIn("granite readiness timeout", report["error"])
        self.assertIn("phase=readiness", report["error"])
        failure = report["error"]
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
        self.assertEqual(entries[1]["error"], failure)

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


class NativeProcessTable(unittest.TestCase):
    def test_start_time_and_command(self):
        parent, command, started, uid = macos.processes(None)[os.getpid()]
        self.assertEqual(parent, os.getppid())
        self.assertEqual(uid, os.getuid())
        self.assertTrue(command)
        self.assertEqual(len(started), 5)
