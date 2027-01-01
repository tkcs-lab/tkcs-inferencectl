"""Check actual release inputs without importing the adapter or loading weights."""

import unittest

import bundle
import deploy
import runtime_manifest as rm


class ProductionRelease(unittest.TestCase):
    def test_initial_release_inputs(self):
        release = "granite-docling-v2-2b-r1"
        source = deploy.SOURCE / "runtime"
        template = rm.read_json(deploy.SOURCE / "manifests" / (release + ".json"))
        self.assertEqual(template["release"], release)
        self.assertEqual(template["schema_version"], 2)
        self.assertEqual(template["repo"], "ibm-granite/granite-docling-v2-2b")
        self.assertEqual(template["revision"], "1188de9c73d1944d15bbd03ea8691fffe9d1ac09")
        self.assertEqual(template["scripts"]["start-model.sh"], rm.sha(source / "start-model.sh"))
        inventory = source / "inventory.json"
        if not inventory.exists() and not (source / "serve_granite.py").exists():
            self.assertIsNone(template["inventory_sha256"])
            self.assertIsNone(template["scripts"]["serve_granite.py"])
            with self.assertRaises(rm.Invalid):
                rm.validate(template, template=True)
            self.skipTest("production adapter and inventory unavailable for verification")

        rm.validate(template, template=True)
        bundle.check_scripts(source, template)
        data = rm.read_json(inventory, "7d5b669c5eacf97439c93fb2cbfe5f2411118470d65423ad2232d6cfefda9f73")
        self.assertEqual(set(data), {"packages", "python", "implementation", "platform"})
        for key, value in (("python", "3.15.3"), ("implementation", "cpython"), ("platform", "darwin-arm64")):
            self.assertEqual(data[key], value)
            self.assertEqual(template[key], value)
        packages = data["packages"]
        rm.check_pins(packages)
        self.assertEqual(len(packages), 70)
        self.assertTrue(template["required"].items() <= packages.items())
        self.assertEqual(rm.inventory_digest(packages), template["inventory_sha256"])
