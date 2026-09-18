import hashlib
import tempfile
import unittest
from pathlib import Path

from tiktok_remix.assets import build_asset_manifest


class AssetManifestTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.job = Path(self.temporary.name) / "job"
        self.job.mkdir()

    def tearDown(self):
        self.temporary.cleanup()

    def test_asset_manifest_rejects_external_unregistered_media(self):
        with self.assertRaisesRegex(ValueError, "asset outside job"):
            build_asset_manifest(self.job, [Path("/tmp/unregistered.wav")])

    def test_manifest_uses_job_relative_path_and_current_hash(self):
        asset = self.job / "audio" / "voice.wav"
        asset.parent.mkdir()
        asset.write_bytes(b"voice")

        manifest = build_asset_manifest(self.job, [asset])

        self.assertEqual(manifest["assets"][0]["file"], "audio/voice.wav")
        self.assertEqual(
            manifest["assets"][0]["sha256"],
            hashlib.sha256(b"voice").hexdigest(),
        )

    def test_manifest_rejects_declared_hash_that_is_not_current(self):
        asset = self.job / "audio" / "voice.wav"
        asset.parent.mkdir()
        asset.write_bytes(b"voice")

        with self.assertRaisesRegex(ValueError, "asset hash mismatch"):
            build_asset_manifest(
                self.job,
                [asset],
                metadata={asset: {"sha256": "0" * 64}},
            )

    def test_manifest_rejects_symlink_in_any_parent_component(self):
        real = self.job / "real"
        real.mkdir()
        (real / "voice.wav").write_bytes(b"voice")
        (self.job / "linked").symlink_to(real, target_is_directory=True)

        with self.assertRaisesRegex(ValueError, "asset parent symlink"):
            build_asset_manifest(self.job, [self.job / "linked/voice.wav"])


if __name__ == "__main__":
    unittest.main()
