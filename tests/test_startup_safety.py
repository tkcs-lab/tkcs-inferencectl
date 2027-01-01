"""Hypothetical safety and parser cases, separate from the four native traces."""
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import unittest
from unittest.mock import patch

import controller as ctl
import macos
from tests.test_controller import Fixture


class JobFields(unittest.TestCase):
    def parse(self, extra="", state="running", indent="\t"):
        text = f"gui/501/example = {{\n\tpath = /agent\n\tstate = {state}\n{extra}}}\n"
        return macos.parse_job(text.replace("\t", indent), "/agent")

    def test_only_direct_fields(self):
        for indent in ("\t", "    "):
            job = self.parse("\tenvironment = {\n\t\tstate = SECRET\n\t\tpid = 999\n\t}\n"
                             "\tcoalition = {\n\t\truns = 1\n\t\tlast exit code = 23\n\t}\n"
                             "\tpid = 41\n", "Unknown  value", indent)
            self.assertEqual(job, macos.Job("Unknown  value", 41))

    def test_bad_required_fields(self):
        for value in ("state = running", "path = /agent", "pid = 41\n\tpid = 41",
                      "pid = 0", "pid = -2", "pid = 1", "pid = 41junk", "pid = ",
                      "pid=41", "pid = 2147483648", "pid = {", "state = "):
            with self.subTest(value=value), self.assertRaises(macos.Refused):
                self.parse("\t" + value + "\n")
        for state in ("", " ", "unloaded"):
            with self.subTest(state=state), self.assertRaises(macos.Refused):
                self.parse(state=state)
        with self.assertRaises(macos.Refused):
            macos.parse_job("job = {\n\tpath = /agent\n\tstate = running\n", "/agent")
        with self.assertRaises(macos.Refused):
            macos.parse_job("job = {\n\tpath = /wrong\n\tstate = running\n}", "/agent")

    def test_optional_numbers(self):
        for key in ("runs", "last exit code"):
            for raw in ("", "-1", "1.5", "23?", "(never exited)", "9" * 100,
                        "1\n\t" + key + " = 1", "1\n\t" + key + "=2"):
                job = self.parse(f"\t{key} = {raw}\n")
                self.assertIsNone(job.runs if key == "runs" else job.exit_code)


class StartupSafety(Fixture):
    def setUp(self):
        super().setUp()
        self.install()
        self.host.jobs["ollama"] = 41
        self.host.endpoints["ollama"] = None
        self.start = ctl.Startup(self.mac, "ollama", 10, None)
        self.start.phase = "acquisition"

    def poll(self, first="running", last=None):
        states = iter((first, last if last is not None else first))
        job = self.mac.job

        def read(name, deadline):
            result = job(name, deadline)
            return result._replace(state=next(states)) if name == "ollama" else result

        with patch.object(self.mac, "job", read):
            return self.start.inspect()

    def proxy(self):
        self.host.extra = {41: (1, "/usr/libexec/xpcproxy name.tkcs.ollama"), 42: (1, "other")}

    def test_foreign_process_or_mismatched_label_at_registered_pid(self):
        for parent, cmd in ((1, "/tmp/xpcproxy"), (1, "xpcproxy name.tkcs.granite"),
                            (55, "xpcproxy"), (1, "other"), (1, "ollama runner")):
            self.proxy()
            self.host.extra[41] = (parent, cmd)
            with self.subTest(cmd=cmd), self.assertRaisesRegex(macos.Refused, "process identity"):
                self.poll("xpcproxy")

    def test_foreign_runtime_alongside_real_proxy(self):
        self.proxy()
        self.host.extra[90] = (1, "/elsewhere/ollama serve")
        with self.assertRaisesRegex(macos.Refused, "unmanaged"):
            self.poll("xpcproxy")

    def test_foreign_uid_cannot_be_a_server(self):
        self.host.uids[41] = os.getuid() + 1
        self.host.endpoints.clear()
        with self.assertRaisesRegex(macos.Refused, "process identity"):
            self.poll("xpcproxy")
        self.assertFalse(ctl.status(self.mac)["runtimes"]["ollama"]["ownership_verified"])

    def test_proxy_with_unexplained_listener(self):
        self.proxy()
        for owner in (41, 90):
            self.host.endpoints["ollama"] = owner
            with self.subTest(owner=owner), self.assertRaisesRegex(macos.Refused, "listener"):
                self.poll("xpcproxy")

    def test_acquired_process_cannot_revert_to_proxy(self):
        self.assertIsNotNone(self.poll())
        self.proxy()
        with self.assertRaisesRegex(macos.Refused, "ownership changed"):
            self.poll("unfamiliar")

    def test_corroborated_runtime_cannot_revert_to_proxy_before_readiness(self):
        for closing_state in ("unfamiliar", "running"):
            with self.subTest(closing_state=closing_state):
                self.host.extra.clear()
                self.start = ctl.Startup(self.mac, "ollama", 10, None)
                self.start.phase = "acquisition"
                pending = self.poll("unfamiliar", closing_state)
                self.assertIsNotNone(pending)
                if closing_state == "running":
                    self.assertIn("changed", pending)
                first, last = self.start.before["ollama"], self.start.after["ollama"]
                self.assertIsNotNone(first["generation"])
                self.assertEqual(first["generation"], last["generation"])
                self.assertFalse(first["seen_listeners"] | last["seen_listeners"])
                self.assertIsNone(self.start.generation)
                self.assertEqual(self.start.phase, "acquisition")
                self.proxy()  # Same registered PID and start time, wrong direction of exec.
                with self.assertRaisesRegex(macos.Refused, "ownership changed"):
                    self.poll("unfamiliar")

    def test_new_pid_after_discarded_state_change(self):
        self.assertIn("changed", self.poll("new state", "running"))
        self.assertIsNone(self.start.generation)
        self.host.jobs["ollama"] = 90
        self.host.extra[90] = (1, "ollama serve")
        with self.assertRaisesRegex(macos.Refused, "ownership changed"):
            self.poll("new state")

    def test_new_birth_after_discarded_poll(self):
        self.assertIn("changed", self.poll("xpcproxy", "running"))
        processes = macos.processes

        def replace(deadline):
            table = processes(deadline)
            table[41] = table[41]._replace(started=("different",))
            return table

        with patch.object(macos, "processes", replace), self.assertRaisesRegex(macos.Refused, "ownership changed"):
            self.poll("unknown state")

    def test_listener_replacement_despite_discarded_state_change(self):
        self.host.jobs = {"granite": 51}
        start = ctl.Startup(self.mac, "granite", 10, None)
        job = self.mac.job
        states = iter(("running", "new state"))

        def read(name, deadline):
            result = job(name, deadline)
            return result._replace(state=next(states)) if name == "granite" else result

        with patch.object(self.mac, "job", read):
            self.assertIn("changed", start.inspect())
        self.host.extra[53] = (51, "python serve_granite.py")
        self.host.endpoints["granite"] = 53
        with self.assertRaisesRegex(macos.Refused, "listener ownership changed"):
            start.inspect()

    def test_unfamiliar_state_never_authorizes_or_resets(self):
        self.host.endpoints.clear()
        self.assertIsNotNone(self.poll("previously unseen"))
        self.assertIsNone(self.start.generation)
        self.assertIn("changed", self.poll("previously unseen", "running"))
        self.assertIsNone(self.poll())
        confirmed = self.start.generation, self.start.listener
        self.assertIsNotNone(self.poll("previously unseen"))
        self.assertEqual((self.start.generation, self.start.listener), confirmed)
        self.assertIsNone(self.poll())

    def test_early_exit_needs_unambiguous_metadata(self):
        self.host.jobs["ollama"] = None
        original = self.host.launchctl

        def read(action, *args):
            rc, text, err = original(action, *args)
            return rc, text.replace("}\n", extra + "}\n"), err

        with patch.object(self.host, "launchctl", read):
            for extra in ("", "\truns = 1\n", "\tlast exit code = 23\n",
                          "\truns = 0\n\tlast exit code = 23\n",
                          "\truns = 1\n\tlast exit code = 23\n\tlast exit code = 0\n",
                          "\truns = 1\n\truns = 1\n\tlast exit code = 23\n"):
                self.assertIsNotNone(self.start.inspect())
            extra = "\truns = 1\n\tlast exit code = 23\n"
            with self.assertRaisesRegex(macos.Refused, "exited"):
                self.start.inspect()

    def test_sampler_and_controller_bound_and_escape_state(self):
        raw = 'Odd "quoted" \\ value\t\x1b' + "z" * 140 + "TAIL"
        original = self.host.launchctl

        def read(action, *args):
            rc, text, err = original(action, *args)
            return rc, text.replace("state = running", "state = " + raw), err

        docs = (Path(__file__).parents[1] / "docs/acceptance.md").read_text()
        sampler = docs.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        out = io.StringIO()
        with patch.object(self.host, "launchctl", read):
            self.assertIsNotNone(self.start.inspect())
            failure = str(self.start.failure("test"))
            with patch.object(macos, "worker_home", return_value=self.home), \
                    patch("time.sleep", side_effect=KeyboardInterrupt), \
                    redirect_stdout(out), redirect_stderr(io.StringIO()):
                exec(compile(sampler, "docs/acceptance.md", "exec"), {})
        job = json.loads(out.getvalue().splitlines()[1])
        self.assertEqual(job["state"], raw[:93] + "...")
        self.assertIn(json.dumps(job["state"]), failure)
        for text in (out.getvalue(), failure):
            for forbidden in ("TAIL", "\t", "\x1b", "unrecognized"):
                self.assertNotIn(forbidden, text)
