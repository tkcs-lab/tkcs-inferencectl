"""Check actual release inputs without importing the adapter or loading weights."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import bundle
import deploy
import runtime_manifest as rm


RELEASE = "granite-docling-v2-2b-r1"
SOURCE = deploy.SOURCE / "runtime"
TEMPLATE = deploy.SOURCE / "manifests" / (RELEASE + ".json")
INVENTORY = SOURCE / "inventory.json"


class ProductionRelease(unittest.TestCase):
    def test_initial_release_inputs(self):
        template = rm.read_json(TEMPLATE)
        self.assertEqual(template["release"], RELEASE)
        self.assertEqual(template["schema_version"], 2)
        self.assertEqual(template["repo"], "ibm-granite/granite-docling-v2-2b")
        self.assertEqual(template["revision"], "1188de9c73d1944d15bbd03ea8691fffe9d1ac09")
        rm.validate(template, template=True)
        bundle.check_scripts(SOURCE, template)
        data = rm.read_json(INVENTORY, "7d5b669c5eacf97439c93fb2cbfe5f2411118470d65423ad2232d6cfefda9f73")
        self.assertEqual(set(data), {"packages", "python", "implementation", "platform"})
        for key, value in (("python", "3.15.3"), ("implementation", "cpython"), ("platform", "darwin-arm64")):
            self.assertEqual(data[key], value)
            self.assertEqual(template[key], value)
        packages = data["packages"]
        rm.check_pins(packages)
        self.assertEqual(len(packages), 70)
        self.assertTrue(template["required"].items() <= packages.items())
        self.assertEqual(rm.inventory_digest(packages), template["inventory_sha256"])

    def test_prepare_from_committed_sources_and_retained_files(self):
        # Exercise packaging with all real pins. Placeholder wheel bytes
        # test the file inventory and digest chain only, never installation.
        pins = rm.read_json(INVENTORY)["packages"]
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / "bundle"
            retained = Path(tmp) / "wheels"
            retained.mkdir()
            for name, version in pins.items():
                filename = f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
                (retained / filename).write_bytes(name.encode())
            with patch.object(rm, "host", return_value="darwin-arm64"), \
                    patch.object(bundle, "check_python") as check, \
                    patch.object(bundle, "pip", side_effect=AssertionError("unexpected download")):
                pin = bundle.prepare(TEMPLATE, INVENTORY, SOURCE, package, retained)
                check.assert_called_once_with("3.15.3")
                manifest = bundle.verify(package, pin)
            self.assertEqual(manifest["release"], RELEASE)
            lock = rm.read_json(package / "lock.json", manifest["lock_sha256"])
            self.assertEqual(rm.check_lock(lock, manifest), pins)
