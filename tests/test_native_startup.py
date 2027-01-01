"""Selected pairs of print and process observations from the operator's capture.

Line numbers are one-based. These are asynchronous samples, not atomic snapshots.
Within each trace all live PIDs and second-resolution start times were stable.
The harness captured no commands, paths or numeric UIDs. The test maps the PID
to the simulated runtime, supplies command names, and models no listener as
connection refused. Each pair is held for one poll, without replaying timing.
"""
import json
import os
from pathlib import Path
from unittest.mock import patch

import controller as ctl
import macos
from tests.test_controller import Fixture


TRACES = json.loads((Path(__file__).parent / "fixtures/launchd-27.3.json").read_text())["cases"]


class NativeStartup(Fixture):
    def setUp(self):
        super().setUp()
        self.install()

    def replay(self, case):
        target = "granite" if case == "pre_exec" else "ollama"
        pid = 51 if target == "granite" else 41
        original = self.host.launchctl

        def launchctl(action, *args):
            if action != "print" or not args[-1].endswith("." + target):
                return original(action, *args)
            fields = dict(path=self.layout.agents[target], state=row["state"], runs=row["runs"])
            fields["last exit code"] = row["exit"]
            if row["pid"]:
                fields["pid"] = pid
            body = "".join(f"\t{k} = {v}\n" for k, v in fields.items())
            return 0, f"{args[0]} = {{\n{body}}}\n", ""

        startup = ctl.Startup(self.mac, target, 30, None)
        startup.phase = "acquisition"
        with patch.object(self.host, "launchctl", launchctl):
            for row in TRACES[case]:
                self.host.jobs[target] = pid if row["pid"] else None
                self.host.endpoints[target] = pid if row["listeners"] else None
                self.host.uids[pid] = os.getuid() + (row["same_uid"] is False)
                self.host.extra.clear()
                if row["pid"]:
                    command = "/usr/libexec/xpcproxy name.tkcs." + target
                    if row["state"] == "running":
                        command = "ollama serve"
                        if target == "granite":
                            command = "python serve_granite.py" if row["listeners"] else "bash start-model.sh"
                    self.host.extra[pid] = (row["parent"], command)
                    self.host.extra[pid + 1] = (1, "other")
                self.host.unhealthy = {target} if row["endpoint"] == "warming" else set()
                if not row["pid"]:
                    with self.assertRaisesRegex(macos.Refused, "exited"):
                        startup.inspect()
                    continue
                pending = startup.inspect()
                self.assertEqual(pending is None, row["endpoint"] == "ready", row["lines"])
                if row["state"] == "xpcproxy":
                    self.assertIsNone(startup.generation)
                    self.assertIn("state=xpcproxy ", ctl.startup_evidence(startup.before))
                else:
                    self.assertEqual(startup.generation[0], pid)
        self.assertEqual(self.host.changes, [])

    def test_immediate_uid_transition(self):
        self.replay("immediate")

    def test_delayed_listener_then_warming(self):
        self.replay("delayed")

    def test_same_pid_across_launcher_exec(self):
        self.replay("pre_exec")

    def test_exit_while_registered(self):
        self.replay("exit")
