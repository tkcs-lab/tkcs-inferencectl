"""Small offline Hub cache fixtures. The Xet keys are independent of fixture contents."""

import os
from pathlib import Path
from unittest.mock import patch

import controller
import granite
from macos import Refused
import runtime_manifest as rm
from tests.runtime_fixture import hub_blob
from tests.test_controller import Fixture


ETAG = "c2b92b0eb8d8d94b839f186d4fc6a622dca4e512ca893b5b191439db56cb86a3"
XET = "dd0c23e627f8c7025dd11d92e4f863a716f2310cf041d4dc3ca4f1f06cb22b54"


class HubCache(Fixture):
    def setUp(self):
        super().setUp()
        self.assets = rm.read_json(self.granite / "runtime.json")["assets"]
        self.weights = self.snapshot / "model.safetensors"
        self.blob = self.snapshot.parent.parent / "blobs" / ETAG
        self.payload = hub_blob(self.snapshot, self.weights.name, ETAG, XET)

    def check(self):
        granite.check_assets(self.snapshot, self.assets)

    def test_repository_local_snapshot(self):
        self.blob.unlink()
        self.payload.rename(self.blob)
        for i, name in enumerate(self.assets):
            if name != self.weights.name:
                hub_blob(self.snapshot, name, f"{i:040x}")
        self.check()
        self.weights.unlink()
        self.weights.symlink_to(self.blob)
        self.check()

    def test_mixed_snapshot_and_health_before_stop(self):
        hub_blob(self.snapshot, "tokenizer.json",
                 "15021f1dcf6a15acdd41da0894165be39af26e75ca96b0bcd9db9a444fa62461",
                 "2f61c7dd1e0c3cfef6d24d237a251d9724972214c536a723bf7d3728e1771d08")
        for i, name in enumerate(self.assets):
            if name not in ("model.safetensors", "tokenizer.json"):
                hub_blob(self.snapshot, name, f"{i:040x}")
        self.install()
        controller.transition(self.mac, "coding")
        self.assertTrue(controller.status(self.mac)["healthy"])
        controller.transition(self.mac, "documents", dry_run=True)
        changes = self.host.changes.copy()
        self.payload.chmod(0o422)
        report = controller.status(self.mac)
        self.assertFalse(report["healthy"])
        self.assertEqual(report["granite_packages"]["manifest"]["assets"], "failed")
        self.assertTrue(report["active_runtime_healthy"])
        with self.assertRaises(Refused):
            controller.transition(self.mac, "documents", drained=True)
        self.assertEqual(self.host.changes, changes)

    def test_reject_indirection_even_when_it_ends_at_the_right_file(self):
        foreign = self.cache / "models--other--model/blobs" / ETAG
        foreign.parent.mkdir(parents=True)
        foreign.symlink_to(self.payload)
        external = self.home / "outside"
        external.write_bytes(self.payload.read_bytes())
        alias = self.blob.with_name("alias")
        alias.symlink_to(self.payload)
        for link, targets in (
            (self.weights, [external, foreign, self.payload, f"../../blobs/../blobs/{ETAG}"]),
            (self.blob, [external, foreign, alias, f"../../blobs/dd/../dd/{XET}"]),
        ):
            original = os.readlink(link)
            for target in targets:
                with self.subTest(link=link, target=target), self.assertRaises(rm.Invalid):
                    link.unlink()
                    link.symlink_to(target)
                    self.check()
            link.unlink()
            link.symlink_to(original)
        self.payload.unlink()
        self.payload.symlink_to(external)
        with self.assertRaises(rm.Invalid):
            self.check()

    def test_bad_shards_with_existing_files(self):
        for suffix in ("ff/" + XET, "d/" + XET, XET, "dd/" + XET[:-1], "dd/" + XET + "0",
                       "dd/dd" + "g" * 62, "dd/dd" + "A" * 62, "dd/nested/" + XET):
            bad = self.cache / "blobs" / suffix
            bad.parent.mkdir(parents=True, exist_ok=True)
            bad.write_bytes(self.payload.read_bytes())
            self.blob.unlink()
            self.blob.symlink_to("../../blobs/" + suffix)
            with self.subTest(suffix=suffix), self.assertRaises(rm.Invalid):
                self.check()

    def test_directory_permissions_and_redirection(self):
        for directory in (self.cache, self.blob.parent.parent, self.snapshot.parent, self.snapshot,
                          self.blob.parent, self.payload.parent.parent, self.payload.parent):
            with self.subTest(directory=directory):
                directory.chmod(0o775)
                with self.assertRaises(rm.Invalid):
                    self.check()
                directory.chmod(0o700)
                moved = directory.rename(self.home / "redirect")
                directory.symlink_to(moved, target_is_directory=True)
                with self.assertRaises(rm.Invalid):
                    self.check()
                directory.unlink()
                moved.rename(directory)

    def test_wrong_owner_and_unsafe_files(self):
        local = hub_blob(self.snapshot, "config.json", "a" * 40)
        lstat = Path.lstat
        for path in (self.payload, local, self.snapshot / "model.sig", self.blob,
                     self.weights, self.blob.parent, self.payload.parent):
            def wrong_owner(p):
                info = lstat(p)
                if p == path:
                    return os.stat_result((*info[:4], os.getuid() + 1, *info[5:]))
                return info

            with self.subTest(path=path), patch.object(Path, "lstat", wrong_owner), self.assertRaises(rm.Invalid):
                self.check()
        for path in (self.payload, local, self.snapshot / "model.sig"):
            for mode in (0o620, 0o602, 0):
                path.chmod(mode)
                with self.subTest(path=path, mode=mode), self.assertRaises(rm.Invalid):
                    self.check()
            path.chmod(0o400)
        os.link(self.payload, self.home / "another")
        with self.assertRaises(rm.Invalid):
            self.check()

    def test_missing_dangling_and_loops(self):
        self.payload.unlink()
        with self.assertRaises(rm.Invalid):
            self.check()
        os.mkfifo(self.payload)
        with self.assertRaises(rm.Invalid):
            self.check()
        self.payload.unlink()
        self.payload.symlink_to(self.weights)
        with self.assertRaises(rm.Invalid):
            self.check()
        self.blob.unlink()
        with self.assertRaises(rm.Invalid):
            self.check()
        self.blob.symlink_to(self.blob)
        with self.assertRaises(rm.Invalid):
            self.check()
        self.weights.unlink()
        with self.assertRaises(rm.Invalid):
            self.check()

    def test_shared_contents_and_inventory(self):
        path = hub_blob(self.snapshot, "config.json", "1" * 40, "2" * 64)
        spec = self.assets["config.json"]
        spec["sha256"] = rm.sha(path)
        self.check()
        path.chmod(0o600)
        path.write_bytes(b'{"test":2}'.ljust(spec["bytes"]))
        with self.assertRaisesRegex(rm.Invalid, "modified"):
            self.check()
        del spec["sha256"]
        path.write_bytes(b'{"test":2}')
        with self.assertRaisesRegex(rm.Invalid, "incomplete"):
            self.check()
        for data in (b"{", b"[]", b"{}"):
            path.write_bytes(data.ljust(spec["bytes"]))
            with self.assertRaises(rm.Invalid):
                self.check()
        path.write_bytes(b'{"test":2}'.ljust(spec["bytes"]))
        (self.snapshot / "other.safetensors").touch()
        with self.assertRaisesRegex(rm.Invalid, "inventory"):
            self.check()
