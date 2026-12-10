import base64
import copy
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from threading import Event
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from modules.app_update_services.manifest import canonical
from modules.app_update_services.sources import offline_asset
from modules.config_services import config_store
from modules.capture_services.openwrt.bundle_delta import (
    DeltaIntegrityError,
    apply_delta_bundle,
    build_delta_archive,
)
from modules.capture_services.openwrt.common_bundle_download import prepare_archive
from modules.capture_services.openwrt.common_bundle_manifest import (
    sha256_file,
    verify_bundle_manifest,
)
from modules.capture_services.openwrt.common_bundle_repository import (
    CommonBundleRepository,
    validate_catalog,
)
from tests.test_common_offline_bundle import fixture


class BundleDeltaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.lock_root = self.root / "locks"
        self.lock_patch = patch.object(config_store, "user_config_dir", return_value=self.lock_root)
        self.lock_patch.start()
        self.source = fixture(self.root / "source")
        self.private = Ed25519PrivateKey.generate()
        self.public = base64.b64encode(self.private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
        self.resource = self.root / "resource"
        prepare_archive(self.source.archive, self._sign(self.source.payload), self.resource,
                        Event(), public_key=self.public)
        self.target, self.target_payload, self.target_manifest, self.changed_row = self._target()
        self.delta = self.root / "RouterManager_OpenWrt_Common_Offline_target-delta.zip"
        meta = build_delta_archive(self.source.archive, self.target, self.delta)
        meta.update(filename=self.delta.name,
                    base_sha256=self.source.payload["sha256"],
                    url=offline_asset("common", self.target_payload["sha256"], self.delta.name))
        self.target_payload["delta"] = meta
        self.target_manifest = self._sign(self.target_payload)
        verify_bundle_manifest(self.target_manifest, self.public)

    def tearDown(self):
        self.lock_patch.stop()
        self.tmp.cleanup()

    def _sign(self, payload):
        return canonical({
            "payload": payload,
            "signature": base64.b64encode(self.private.sign(canonical(payload))).decode(),
        })

    def _target(self):
        catalog = copy.deepcopy(self.source.catalog)
        row = catalog["profiles"][0]["packages"][0]
        old_sha = row["sha256"]
        data = b"changed-package-data"
        new_sha = hashlib.sha256(data).hexdigest()
        row.update(sha256=new_sha, size=len(data), blob="objects/" + new_sha)
        raw = json.dumps(catalog, separators=(",", ":")).encode()
        target = self.root / "RouterManager_OpenWrt_Common_Offline_target.zip"
        with zipfile.ZipFile(self.source.archive) as source, zipfile.ZipFile(
                target, "w", zipfile.ZIP_DEFLATED) as output:
            output.writestr("catalog.json", raw)
            for name in source.namelist():
                if name in {"catalog.json", "objects/" + old_sha}:
                    continue
                output.writestr(name, source.read(name))
            output.writestr("objects/" + new_sha, data)
        digest = sha256_file(target)
        objects = validate_catalog(catalog)
        payload = copy.deepcopy(self.source.payload)
        payload.update(
            sha256=digest,
            size=target.stat().st_size,
            filename=target.name,
            catalog_sha256=hashlib.sha256(raw).hexdigest(),
            catalog_size=len(raw),
            unpacked_size=len(raw) + sum(row["size"] for row in objects.values()),
            url=self.source.payload["url"].replace(self.source.payload["sha256"], digest)
                .replace(self.source.payload["filename"], target.name),
        )
        return target, payload, None, row

    def test_delta_contains_catalog_and_only_new_object(self):
        with zipfile.ZipFile(self.delta) as archive:
            names = set(archive.namelist())
            self.assertIn("catalog.json", names)
            self.assertIn("objects/" + self.changed_row["sha256"], names)
            self.assertNotIn("objects/" + self.source.catalog["profiles"][0]["packages"][0]["sha256"], names)
            self.assertEqual(len(names), 2)

    def test_apply_reuses_old_objects_and_switches_receipt_atomically(self):
        result = apply_delta_bundle(self.delta, self.target_manifest, self.resource,
                                    Event(), public_key=self.public)
        repository = CommonBundleRepository(self.resource, self.public)
        self.assertTrue(repository._load())
        self.assertEqual(repository.revision, self.target_payload["sha256"])
        self.assertEqual(repository.object_path(self.changed_row).read_bytes(), b"changed-package-data")
        self.assertTrue(result["delta"])

    def test_corrupt_delta_keeps_previous_receipt(self):
        previous = (self.resource / "current.json").read_bytes()
        corrupt = self.root / "corrupt.zip"
        corrupt.write_bytes(self.delta.read_bytes() + b"corrupt")
        with self.assertRaises(DeltaIntegrityError):
            apply_delta_bundle(corrupt, self.target_manifest, self.resource,
                               Event(), public_key=self.public)
        self.assertEqual((self.resource / "current.json").read_bytes(), previous)

    def test_target_digest_is_part_of_signed_delta_contract(self):
        payload = copy.deepcopy(self.target_payload)
        payload["delta"]["target_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            verify_bundle_manifest(self._sign(payload), self.public)


if __name__ == "__main__":
    unittest.main()
