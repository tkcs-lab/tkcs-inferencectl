"""Deployment, probe and release checks using documentation-only addresses."""

from copy import deepcopy
import json
import os
import plistlib
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch

import controller
import macos
import runtime_manifest as rm
from tests.test_controller import Fixture


class Site(Fixture):
    def exercise(self, ethernet, granite):
        self.settings["ollama"] = dict(bind=ethernet, probe=ethernet, port=21111)
        self.settings["granite"] = dict(bind=granite, probe=granite, port=22222)
        original = plistlib.loads(self.original)
        original["EnvironmentVariables"]["OLLAMA_HOST"] = ethernet + ":21111"
        self.path.write_bytes(plistlib.dumps(original))
        self.install()
        # A new SSH invocation has only the private installed record.
        mac = macos.Mac(macos.Layout(self.home))
        urls = []
        connections = []

        def run(argv, *args, **kwargs):
            if argv[0].endswith("/curl"):
                urls.append(argv[-1])
            return self.host.run(argv, *args, **kwargs)

        def connect(address, timeout):
            connections.append(address)
            return self.host.connect(address, timeout)

        with patch.dict(os.environ, {"OLLAMA_HOST": "remote:1", "TKCS_BIND": "*",
                                     "TKCS_PORT": "3", "HF_HUB_CACHE": "/tmp"}), \
             patch.object(macos, "run", run), patch.object(macos.socket, "create_connection", connect):
            controller.transition(mac, "coding")
            controller.transition(mac, "documents", drained=True)
            result = controller.status(mac)["runtimes"]["granite"]
            self.assertTrue(result["ownership_verified"])
            self.assertEqual((result["bind"], result["probe"], result["port"]), (granite, granite, 22222))
            controller.transition(mac, "standby", drained=True)
            self.assertEqual(controller.status(mac)["active_mode"], "standby")
        self.assertEqual(set(urls), {f"http://{ethernet}:21111/api/ps", f"http://{granite}:22222/healthz"})
        self.assertEqual(set(connections[-2:]), {(ethernet, 21111), (granite, 22222)})
        env = mac.layout.plist("granite")["EnvironmentVariables"]
        self.assertEqual((env["TKCS_BIND"], env["TKCS_PORT"]), (granite, "22222"))
        # Exercise the actual launcher with a non-serving argv recorder.
        (self.granite / "serve_granite.py").write_text("import sys; print(*sys.argv[1:])")
        output = subprocess.check_output(mac.layout.plist("granite")["ProgramArguments"], env=env)
        self.assertEqual(output.decode().strip(), granite + " 22222")

    def test_shared_ethernet(self):
        self.exercise("198.51.100.26", "198.51.100.26")

    def test_separate_ethernet(self):
        self.exercise("203.0.113.9", "192.0.2.90")

    def test_loopback_granite(self):
        self.exercise("203.0.113.9", "127.0.0.1")

    def test_closed_site_schema(self):
        for value in ("*", "0.0.0.0", "::1", "example.org", "127.1", "224.0.0.1",
                      "192.0.2.3;id", "127.0.0.1\n", 123, None):
            with self.subTest(value=value), self.assertRaises(macos.Refused):
                macos.validate_site(dict(self.settings, granite=dict(bind=value, probe=value, port=1)), self.home)
        for value in (True, 1.0, "8095", 0, 65536, 11434):
            with self.assertRaises(macos.Refused):
                macos.validate_site(dict(self.settings, granite=dict(self.settings["granite"], port=value)), self.home)
        for site in (None, {}, dict(self.settings, extra=1), dict(self.settings, granite={}),
                     dict(self.settings, hub_cache=str(self.home / "../cache")),
                     dict(self.settings, granite=dict(self.settings["granite"], probe="127.0.0.1"))):
            with self.assertRaises(macos.Refused):
                macos.validate_site(site, self.home)
        duplicate = self.home / "duplicate"
        duplicate.write_text('{"granite": {}, "granite": {}}')
        with self.assertRaises(rm.Invalid):
            rm.read_json(duplicate)

    def test_nonlocal_never_probed_or_treated_as_release(self):
        self.install()
        self.host.jobs["ollama"] = 41
        with patch.object(macos.socket, "socket", side_effect=OSError), patch.object(macos, "probe") as probe:
            self.assertEqual(controller.status(self.mac)["active_mode"], "unknown")
            with self.assertRaisesRegex(macos.Refused, "not local"):
                controller.transition(self.mac, "documents", drained=True)
            probe.assert_not_called()
        self.assertFalse(self.host.changes)

    def test_site_digest_permissions_and_missing_file(self):
        self.install()
        path = self.layout.current / "site.json"
        original = path.read_bytes()
        changed = deepcopy(self.settings)
        changed["granite"]["port"] += 1
        self.layout.initial_site = None
        for data, mode in ((json.dumps(changed).encode(), 0o600), (original, 0o644), (None, None)):
            if data:
                macos.write_file(path, data, mode)
            else:
                path.unlink()
            with self.assertRaises(macos.Refused):
                controller.transition(self.mac, "coding")
            self.assertFalse(controller.status(self.mac)["controller_healthy"])
        self.assertFalse(self.host.changes)

    def test_ollama_mismatch_never_rewritten(self):
        for value in (None, "0.0.0.0:11434", "192.0.2.10:1111", "192.0.2.11:11434"):
            job = plistlib.loads(self.original)
            env = job["EnvironmentVariables"]
            del env["OLLAMA_HOST"]
            if value:
                env["OLLAMA_HOST"] = value
            data = plistlib.dumps(job)
            self.path.write_bytes(data)
            with self.assertRaisesRegex(macos.Refused, "disagrees"):
                self.install()
            self.assertEqual(data, self.path.read_bytes())
        self.assertFalse(self.layout.current.exists())

    def test_unexpected_server_port(self):
        self.install()
        self.host.jobs["ollama"] = 41
        self.host.endpoints["ollama"] = None

        def run(argv, *args, **kwargs):
            if "-p41" in argv:
                return subprocess.CompletedProcess(argv, 0, "p41\nf4\nn192.0.2.10:1111\n", "")
            return self.host.run(argv, *args, **kwargs)

        with patch.object(macos, "run", run), self.assertRaisesRegex(macos.Refused, "socket"):
            controller.transition(self.mac, "documents", drained=True)
        self.assertFalse(self.host.changes)

    def test_ambiguous_or_wrong_listener_blocks_even_owned_pid(self):
        self.install()
        self.host.jobs["ollama"] = 41
        for address in ("*", "[::]", "192.0.2.123", "192.0.2.10:11434\nf6\nn192.0.2.10"):
            def run(argv, *args, **kwargs):
                if argv[0].endswith("/lsof") and argv[3] == "-iTCP:11434":
                    return subprocess.CompletedProcess(argv, 0, f"p41\nf5\nn{address}:11434\n", "")
                return self.host.run(argv, *args, **kwargs)

            with patch.object(macos, "run", run), self.assertRaisesRegex(macos.Refused, "socket"):
                controller.transition(self.mac, "standby", drained=True)
        self.assertFalse(self.host.changes)

@unittest.skipUnless(sys.platform == "darwin", "requires native macOS lsof")
class NativeListener(unittest.TestCase):
    def test_numeric_fields_and_closure(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            bind, port = sock.getsockname()
            ep = dict(bind=bind, probe=bind, port=port)
            self.assertEqual(macos.listeners(ep, None), {os.getpid()})
            self.assertEqual(macos.listeners(ep, None, os.getpid()), {os.getpid()})
        self.assertEqual(macos.listeners(ep, None), set())
        self.assertEqual(macos.probe("granite", ep, None, None), ("closed", {}))
