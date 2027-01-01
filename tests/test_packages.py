"""End-to-end offline installs with synthetic wheels and a simulated service host."""

from copy import deepcopy
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from unittest.mock import patch
import venv
from zipfile import ZipFile

import bundle
import controller
import deploy
import granite
from macos import Refused
import runtime_manifest as rm
from tests import runtime_fixture as fixture
from tests.test_controller import Fixture


def wheel(directory, name, version, files, requires=""):
    stem = f"{name.replace('-', '_')}-{version}"
    metadata = f"{stem}.dist-info/"
    path = directory / (stem + "-py3-none-any.whl")
    with ZipFile(path, "w") as archive:
        for key, value in files.items():
            archive.writestr(key, value)
        archive.writestr(metadata + "METADATA",
                         f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{requires}\n")
        archive.writestr(metadata + "WHEEL",
                         "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr(metadata + "RECORD", "".join(k + ",,\n" for k in archive.namelist()))


class Packages(Fixture):
    def setUp(self):
        super().setUp()
        self.m = rm.read_json(self.granite / "runtime.json")

    def test_closed_schema_and_non_installable_template(self):
        template = rm.read_json(fixture.TEMPLATE)
        template.update(scripts=self.m["scripts"], inventory_sha256=self.m["inventory_sha256"])
        rm.validate(template, template=True)
        with self.assertRaises(rm.Invalid):
            rm.validate(template)
        for key in self.m:
            bad = self.m.copy()
            del bad[key]
            with self.subTest(key=key), self.assertRaises(rm.Invalid):
                rm.validate(bad)
        for change in (dict(schema_version=True), dict(schema_version=1), dict(runtime="ollama"),
                       dict(release="../other"), dict(release="a/b"), dict(health="https://remote"),
                       dict(platform="linux-x86_64"), dict(repo="a/.."), dict(repo="org/../../r"),
                       dict(revision="main"), dict(ownership="shared"), dict(cache="/tmp"),
                       dict(scripts={"../run": "a" * 64}), dict(parameters=[";id"]),
                       dict(command="/bin/sh"), dict(python="/usr/bin/python"),
                       dict(lock_sha256="b" * 63), dict(required={"mlx": "latest"}),
                       dict(assets={}), dict(assets={"../tokenizer.json": dict(bytes=2)})):
            with self.subTest(change=change), self.assertRaises(rm.Invalid):
                rm.validate(dict(self.m, **change))
        for value in (True, 1.5, 0, -1):
            m = deepcopy(self.m)
            m["assets"]["model.sig"]["bytes"] = value
            with self.assertRaises(rm.Invalid):
                rm.validate(m)
        path = self.granite / "runtime.json"
        path.write_text('{"release":"bad",' + json.dumps(self.m)[1:])
        with self.assertRaises(rm.Invalid):
            rm.load(self.granite, rm.sha(path))

    def test_correctly_hashed_conflicting_adapter_metadata_is_refused(self):
        path = self.granite / "model.json"
        for field in ("model", "model_id", "repo_id", "model_revision", "mlx_vlm_version"):
            path.write_text(json.dumps({**self.info, field: "conflict"}))
            fixture.approve(self.granite, self.m)
            with self.subTest(field=field), self.assertRaisesRegex(Refused, "identity"):
                deploy.candidate(self.layout, self.granite)
        self.assertFalse(self.host.changes)

    def test_staged_pin_and_record_must_agree_with_selection(self):
        self.install()
        self.host.jobs["ollama"] = 41
        marker = self.granite / "staging.sha256"
        original = marker.read_bytes()
        marker.write_bytes(b"b" * 64)
        with self.assertRaisesRegex(Refused, "staging pin"):
            controller.transition(self.mac, "documents", drained=True)
        marker.write_bytes(original)
        record = self.layout.installation()
        del record["selected"]
        (self.layout.current / "manifest.json").write_text(json.dumps(record))
        with self.assertRaisesRegex(Refused, "installation record"):
            controller.transition(self.mac, "documents", drained=True)
        self.assertFalse(self.host.changes)

    def test_lock_validation(self):
        lock = rm.read_json(self.granite / "lock.json")
        for change in (dict(version="999"), dict(version="1 --index-url x"),
                       dict(file="../mlx.whl"), dict(sha256=None), dict(url="http://example")):
            bad = deepcopy(lock)
            bad["wheels"]["mlx"].update(change)
            with self.assertRaises(rm.Invalid):
                rm.check_lock(bad, self.m)
        del lock["wheels"]["mlx"]
        with self.assertRaises(rm.Invalid):
            rm.check_lock(lock, self.m)

    def test_missing_or_drifted_manifest_lock_or_asset_before_stop(self):
        asset = self.snapshot / "model.safetensors"
        self.m["assets"][asset.name]["sha256"] = rm.sha(asset)
        fixture.approve(self.granite, self.m)
        self.install()
        self.host.jobs["ollama"] = 41
        for path in (self.granite / "runtime.json", self.granite / "lock.json", asset):
            original = path.read_bytes()
            path.unlink()
            for replacement in (None, b"0" * len(original)):
                if replacement:
                    path.write_bytes(replacement)
                with self.assertRaises(Refused):
                    controller.transition(self.mac, "documents", drained=True)
                self.assertEqual(controller.status(self.mac)["granite_packages"]["manifest"]
                                 ["validation"], "failed")
            path.write_bytes(original)
        self.assertFalse(self.host.changes)

    def test_redirected_environment_and_package_refused(self):
        self.install()
        self.host.jobs["ollama"] = 41
        for path in (self.venv, self.granite):
            renamed = path.rename(self.home / "elsewhere")
            path.symlink_to(renamed)
            with self.assertRaises(Refused):
                controller.transition(self.mac, "documents", drained=True)
            path.unlink()
            renamed.rename(path)
        with self.assertRaises((Refused, rm.Invalid)):
            deploy.candidate(self.layout, self.home / "granite-docling-v2-2b-r1")
        self.assertFalse(self.host.changes)

    def make_bundle(self, omit_dependency=False):
        # Simulate the acquisition host's pip download. Installation below uses real pip.
        pins = dict(self.m["required"])
        if not omit_dependency:
            pins["transitive-lib"] = "1.2.3"

        def download(*args):
            self.assertEqual(args[0], "download")
            self.assertIn("--no-deps", args)
            self.assertIn("--only-binary=:all:", args)
            wheels = Path(args[args.index("--dest") + 1])
            files = {str(p.relative_to(self.site)): p.read_bytes() for p in self.site.rglob("*.py")}
            for name, version in pins.items():
                wheel(wheels, name, version, files if name == "mlx" else {},
                      "Requires-Dist: transitive-lib==1.2.3\n" if name == "mlx" else "")

        config = self.home / "template.json"
        config.write_text(json.dumps(dict(self.m, release="candidate",
                                          lock_sha256=None, inventory_sha256=rm.inventory_digest(pins))))
        inventory = self.home / "inventory.json"
        inventory.write_text(json.dumps(dict(platform="darwin-arm64", implementation="cpython",
                                             python=platform.python_version(), packages=pins)))
        output = self.home / "offline bundle"
        with patch.object(bundle, "pip", download):
            pin = bundle.prepare(config, inventory, self.granite, output)
        return output, pin

    def test_retained_wheels_rebuild_same_portable_bundle(self):
        source, pin = self.make_bundle()
        rebuilt = self.home / "rebuilt"
        template = self.home / "template.json"
        inventory = self.home / "inventory.json"
        # Only the two reviewed scripts are build inputs, even on a different host.
        scripts = self.home / "runtime"
        scripts.mkdir()
        for name in fixture.SCRIPTS:
            shutil.copyfile(source / name, scripts / name)
        with patch.object(bundle, "pip", side_effect=AssertionError("unexpected acquisition")):
            self.assertEqual(bundle.prepare(template, inventory, scripts, rebuilt,
                                            source / "wheels"), pin)
        m = bundle.verify(rebuilt, pin)
        self.assertFalse((rebuilt / "model.json").exists())
        self.assertNotIn(str(self.home), (rebuilt / "runtime.json").read_text())
        other = self.home / "other hub"
        self.assertNotEqual(granite.model_bytes(other, m), granite.model_bytes(self.cache, m))
        data = rm.read_json(inventory)
        del data["packages"]["transitive-lib"]
        inventory.write_text(json.dumps(data))
        with self.assertRaisesRegex(rm.Invalid, "inventory"):
            bundle.prepare(template, inventory, scripts, self.home / "bad", source / "wheels")

    def test_retire_and_restage_same_artifact_with_relocated_cache(self):
        source, pin = self.make_bundle()
        self.install()
        directory = deploy.stage(self.layout, source, pin)
        deploy.activate(self.mac, directory.name, True)
        controller.transition(self.mac, "standby")
        previous_pin = rm.sha(self.granite / "runtime.json")
        old_record = self.layout.installation()
        model = (directory / "model.json").read_bytes()
        old_agent = self.layout.agents["granite"].read_bytes()
        weights = self.snapshot / "model.safetensors"
        inode = weights.stat().st_ino
        args = ["deploy.py", "retire-for-restage", str(source), pin, "--drained"]
        with patch.object(deploy, "worker_home", return_value=self.home), patch.object(sys, "argv", args):
            with self.layout.lock(), patch("sys.stderr"):
                self.assertEqual(deploy.main(), 1)
            self.assertTrue(directory.is_dir())
            self.assertEqual(deploy.main(), 0)
        self.assertFalse(self.layout.current.exists())
        self.assertFalse(self.layout.releases.exists())
        archive, = self.layout.root.glob("rollback-*")
        self.assertEqual(rm.read_json(archive / "retired/manifest.json"), old_record)
        self.assertEqual((archive / "name.tkcs.granite.plist").read_bytes(), old_agent)
        self.assertEqual((archive / "releases" / directory.name / "model.json").read_bytes(), model)
        previous = archive / "releases" / old_record["previous"]["release"]
        self.assertEqual(rm.sha(previous / "runtime.json"), previous_pin)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(weights.stat().st_ino, inode)
        cache = self.cache.rename(self.home / "relocated hub")
        self.settings["hub_cache"] = str(cache)
        with self.layout.lock():
            self.assertEqual(deploy.stage(self.layout, source, pin), directory)
            deploy.candidate(self.layout, directory)
            deploy.install(self.mac, directory)
        self.assertEqual(rm.sha(directory / "runtime.json"), pin)
        self.assertEqual((directory / "model.json").read_bytes(),
                         granite.model_bytes(cache, rm.read_json(directory / "runtime.json")))
        self.assertNotEqual((directory / "model.json").read_bytes(), model)
        self.assertEqual((cache / weights.relative_to(self.cache)).stat().st_ino, inode)
        self.assertIsNone(self.layout.installation()["previous"])
        self.assertEqual(controller.status(self.mac)["active_mode"], "standby")
        self.assertFalse(self.host.changes)

    def test_retirement_requires_safe_maintenance_and_exact_bundle(self):
        source, pin = self.make_bundle()
        self.install()
        directory = deploy.stage(self.layout, source, pin)
        deploy.activate(self.mac, directory.name, True)
        retire = deploy.retire_for_restage
        with self.assertRaisesRegex(Refused, "drain"):
            retire(self.mac, source, pin, False)
        with self.assertRaisesRegex(Refused, "pin"):
            retire(self.mac, source, "0" * 64, True)
        self.layout.pending.touch()
        with self.assertRaisesRegex(Refused, "activation"):
            retire(self.mac, source, pin, True)
        self.layout.pending.unlink()
        self.host.jobs["ollama"] = 41
        with self.assertRaisesRegex(Refused, "maintenance"):
            retire(self.mac, source, pin, True)
        self.host.jobs.clear()
        self.host.endpoints["granite"] = 99
        with self.assertRaisesRegex(Refused, "maintenance"):
            retire(self.mac, source, pin, True)
        self.host.endpoints.clear()
        journal = controller.Journal(self.layout)
        journal.record("standby", "failed", release_pids=[99])
        with self.assertRaisesRegex(Refused, "transition"):
            retire(self.mac, source, pin, True)
        journal.record("standby", "success")
        (source / "lock.json").write_text("{}")
        with self.assertRaises(rm.Invalid):
            retire(self.mac, source, pin, True)
        self.assertTrue(directory.is_dir())
        self.assertEqual(self.layout.installation()["selected"], directory.name)
        self.assertFalse(list(self.layout.root.glob("rollback-*")))
        self.assertFalse(self.host.changes)

    def test_interruption_after_archiving_releases_preserves_evidence(self):
        source, pin = self.make_bundle()
        directory = deploy.stage(self.layout, source, pin)
        deploy.install(self.mac, directory)
        rename = Path.rename

        def interrupt(path, target):
            if path == self.layout.agents["granite"]:
                raise InterruptedError
            return rename(path, target)

        with self.layout.lock(), patch.object(Path, "rename", interrupt), self.assertRaises(InterruptedError):
            deploy.retire_for_restage(self.mac, source, pin, True)
        with self.assertRaises(Refused):
            controller.transition(self.mac, "documents")
        with self.layout.lock():
            deploy.uninstall(self.mac)
        self.assertEqual(self.path.read_bytes(), self.original)
        saved, = self.layout.root.glob("rollback-*/releases/candidate/runtime.json")
        self.assertEqual(rm.sha(saved), pin)
        self.assertFalse(self.host.changes)

    def test_fresh_stage_at_custom_cache(self):
        source, pin = self.make_bundle()
        fixture.hub_blob(self.snapshot, "model.safetensors", "a" * 64, "b" * 64)
        cache = self.cache.rename(self.home / "retained hub")
        self.settings["hub_cache"] = str(cache)
        staged = deploy.stage(self.layout, source, pin)
        m = bundle.verify(source, pin)
        self.assertEqual(rm.sha(staged / "runtime.json"), pin)
        model = staged / "model.json"
        self.assertEqual(model.read_bytes(), granite.model_bytes(cache, m))
        model.write_bytes(model.read_bytes() + b" ")
        with self.assertRaisesRegex(Refused, "model.json"):
            deploy.candidate(self.layout, staged)

    def test_offline_install_is_independent_and_reuses_cache(self):
        self.install()
        self.host.jobs["ollama"] = 41
        source, pin = self.make_bundle()
        weights = self.snapshot / "model.safetensors"
        ino = weights.stat().st_ino
        with self.layout.lock(), patch.dict(os.environ, {"PIP_INDEX_URL": "https://invalid.invalid"}):
            package = deploy.stage(self.layout, source, pin)
        shutil.rmtree(source)
        self.assertFalse((package / ".venv").is_symlink())
        self.assertFalse(list(package.rglob("*.safetensors")))
        self.assertEqual(ino, weights.stat().st_ino)
        self.assertEqual(controller.status(self.mac)["granite_packages"]["staged"], ["candidate"])
        deploy.candidate(self.layout, package)
        raw = subprocess.check_output([package / ".venv/bin/python", "-I", "-B",
                                       deploy.SOURCE / "inventory.py"])
        self.assertEqual(json.loads(raw)["packages"]["transitive-lib"], "1.2.3")
        metadata, = (package / ".venv").rglob("transitive_lib-*.dist-info/METADATA")
        metadata.unlink()
        with self.assertRaisesRegex(Refused, "versions"):
            deploy.candidate(self.layout, package)
        self.assertFalse(self.host.changes)

    def test_pip_check_blocks_incomplete_lock_and_partial_stage_can_be_removed(self):
        source, pin = self.make_bundle(omit_dependency=True)
        with self.assertRaises(subprocess.CalledProcessError):
            deploy.stage(self.layout, source, pin)
        package = self.layout.releases / "candidate"
        self.assertFalse((package / "approved.json").exists())
        with self.assertRaises(OSError):
            deploy.candidate(self.layout, package)
        deploy.remove_release(self.mac, "candidate", True)
        self.assertFalse(package.exists())
        self.assertTrue(self.snapshot.is_dir())

    def test_interrupted_stage_cannot_replace_or_activate_over_an_existing_owner(self):
        self.install()
        self.host.jobs["ollama"] = 41
        source, pin = self.make_bundle()
        with patch.object(bundle, "provision", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                deploy.stage(self.layout, source, pin)
        packages = controller.status(self.mac)["granite_packages"]
        self.assertEqual(packages["selected"], "granite-docling-v2-2b-r1")
        self.assertEqual(packages["incomplete"], ["candidate"])
        with self.assertRaises(FileExistsError):
            deploy.stage(self.layout, source, pin)
        with self.assertRaises(Refused):
            deploy.activate(self.mac, "candidate", True)
        self.assertFalse(self.host.changes)
        self.host.jobs.clear()
        with self.assertRaises(OSError):
            deploy.activate(self.mac, "candidate", True)
        deploy.remove_release(self.mac, "candidate", True)
        self.assertTrue(self.granite.exists())

    def test_bundle_integrity_before_venv_creation(self):
        source, pin = self.make_bundle()
        for path in (source / "lock.json", source / "runtime.json",
                     source / "serve_granite.py", next((source / "wheels").iterdir())):
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            with self.assertRaises(rm.Invalid):
                deploy.stage(self.layout, source, pin)
            path.write_bytes(original)
        with self.assertRaises(rm.Invalid):
            deploy.stage(self.layout, source, "0" * 64)
        self.assertFalse((self.layout.releases / "candidate").exists())


class Upgrades(Fixture):
    def setUp(self):
        super().setUp()
        self.install()
        self.original_agent = self.layout.agents["granite"].read_bytes()
        self.managed = self.path.read_bytes()
        self.add_package("update")

    def add_package(self, name):
        directory = self.layout.releases / name
        directory.mkdir(mode=0o700)
        venv.EnvBuilder(symlinks=True, with_pip=False).create(directory / ".venv")
        shutil.copytree(self.site, directory / self.site.relative_to(self.granite), dirs_exist_ok=True)
        for filename in (*fixture.SCRIPTS, "model.json", "lock.json"):
            shutil.copy(self.granite / filename, directory)
        m = rm.read_json(self.granite / "runtime.json")
        # A compatible package can change the adapter and revision together.
        m["release"] = name
        m["revision"] = "a" * 40
        snapshot = self.snapshot.parent / m["revision"]
        shutil.copytree(self.snapshot, snapshot, dirs_exist_ok=True)
        model = directory / "model.json"
        model.write_text(json.dumps(dict(self.info, path=str(snapshot), revision=m["revision"]), sort_keys=True))
        script = directory / "serve_granite.py"
        script.write_text("raise RuntimeError('new adapter executed')")
        m["scripts"][script.name] = rm.sha(script)
        fixture.approve(directory, m)

    def test_revalidate_shared_blobs_on_activation_and_rollback(self):
        update = self.snapshot.parent / ("a" * 40)
        for snapshot, release in ((update, "update"), (self.snapshot, None)):
            payload = fixture.hub_blob(snapshot, "model.safetensors", snapshot.name, snapshot.name[:1] * 64)
            before = self.layout.installation()
            payload.chmod(0o666)
            with self.assertRaises(Refused):
                deploy.activate(self.mac, release, True)
            self.assertEqual(self.layout.installation(), before)
            payload.chmod(0o400)
            deploy.activate(self.mac, release, True)
        self.assertEqual(self.layout.agents["granite"].read_bytes(), self.original_agent)
        self.assertFalse(self.host.changes)

    def test_exclusive_activation_rollback_and_cleanup(self):
        self.host.jobs["ollama"] = 41
        with self.assertRaisesRegex(Refused, "maintenance"):
            deploy.activate(self.mac, "update", True)
        self.host.jobs.clear()
        with self.assertRaisesRegex(Refused, "drain"):
            deploy.activate(self.mac, "update", False)
        deploy.activate(self.mac, "update", True)
        status = controller.status(self.mac)
        self.assertEqual(status["granite_packages"]["selected"], "update")
        self.assertEqual(status["granite_packages"]["rollback"], "granite-docling-v2-2b-r1")
        self.assertEqual(status["runtimes"]["granite"]["configured_revision"], "a" * 40)
        self.host.jobs["granite"] = 51
        self.assertFalse(controller.status(self.mac)["runtimes"]["granite"]["identity_matches"])
        self.host.granite_health = self.host.granite_health.replace(fixture.REVISION, "a" * 40)
        self.assertTrue(controller.status(self.mac)["runtimes"]["granite"]["healthy"])
        self.host.jobs.clear()
        deploy.activate(self.mac, None, True)
        self.assertEqual(self.layout.agents["granite"].read_bytes(), self.original_agent)
        for name in ("update", "granite-docling-v2-2b-r1", "../../hub"):
            with self.assertRaises((Refused, rm.Invalid)):
                deploy.remove_release(self.mac, name, True)
        self.add_package("third")
        deploy.activate(self.mac, "third", True)
        deploy.remove_release(self.mac, "update", True)
        self.assertFalse((self.layout.releases / "update").exists())
        self.assertTrue(self.snapshot.is_dir())
        self.assertEqual(self.path.read_bytes(), self.managed)
        self.assertFalse(self.host.changes)

    def test_failed_candidate_and_unresolved_transition_leave_selection_unchanged(self):
        package = self.layout.releases / "update"
        (package / "lock.json").write_text("{}")
        with self.assertRaises(Refused):
            deploy.activate(self.mac, "update", True)
        controller.Journal(self.layout).record("coding", release_pids=[99])
        with self.assertRaisesRegex(Refused, "reconcile"):
            deploy.activate(self.mac, "update", True)
        self.assertEqual(self.original_agent, self.layout.agents["granite"].read_bytes())
        self.assertFalse(self.host.changes)

    def test_explicit_rollback_from_invalid_active_selection(self):
        with self.layout.lock():
            deploy.activate(self.mac, "update", True)
        self.host.granite_health = self.host.granite_health.replace(fixture.REVISION, "a" * 40)
        controller.transition(self.mac, "documents")
        (self.layout.releases / "update/runtime.json").write_bytes(b"corrupt")
        with self.layout.lock():
            with self.assertRaisesRegex(Refused, "maintenance"):
                deploy.activate(self.mac, None, True)
            deploy.candidate(self.layout, self.granite)
        controller.transition(self.mac, "standby", drained=True)
        with self.layout.lock():
            with self.assertRaisesRegex(Refused, "drain"):
                deploy.activate(self.mac, None, False)
            deploy.activate(self.mac, None, True)
        self.assertEqual(self.layout.agents["granite"].read_bytes(), self.original_agent)
        self.assertEqual(self.path.read_bytes(), self.managed)
        report = controller.status(self.mac)
        self.assertTrue(report["healthy"])
        self.assertTrue(report["mode_availability"]["documents"]["available"])
        self.assertEqual(report["active_mode"], "standby")
        self.assertEqual(self.host.changes[-1], ("bootout", "granite"))
        self.assertFalse(self.host.jobs)

    def test_invalid_selection_cannot_skip_rollback_candidate_checks(self):
        with self.layout.lock():
            deploy.activate(self.mac, "update", True)
            (self.layout.releases / "update/lock.json").unlink()
            (self.granite / "lock.json").unlink()
            with self.assertRaises(Refused):
                deploy.activate(self.mac, None, True)
        self.assertEqual(self.layout.installation()["selected"], "update")
        self.assertFalse(self.layout.pending.exists())
        self.assertFalse(self.host.changes)

    def test_interrupted_activation_before_commit(self):
        write = deploy.write_file

        def interrupt(path, *args, **kwargs):
            if path == self.layout.current / "manifest.json":
                raise InterruptedError
            write(path, *args, **kwargs)

        with patch.object(deploy, "write_file", interrupt), self.assertRaises(InterruptedError):
            deploy.activate(self.mac, "update", True)
        self.assertTrue(controller.status(self.mac)["granite_packages"]["activation_pending"])
        with self.assertRaisesRegex(Refused, "activation interrupted"):
            controller.transition(self.mac, "coding")
        deploy.recover_activation(self.mac, True)
        self.assertEqual(self.layout.agents["granite"].read_bytes(), self.original_agent)
        self.assertFalse(self.host.changes)

    def test_interrupted_activation_after_commit(self):
        unlink = Path.unlink

        def interrupt(path, *args, **kwargs):
            if path == self.layout.pending:
                raise InterruptedError
            unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", interrupt), self.assertRaises(InterruptedError):
            deploy.activate(self.mac, "update", True)
        deploy.recover_activation(self.mac, True)
        self.assertEqual(self.layout.installation()["selected"], "update")
        deploy.activate(self.mac, None, True)
        self.assertEqual(self.layout.agents["granite"].read_bytes(), self.original_agent)
