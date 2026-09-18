import hashlib
import json
import tempfile
import unittest
from pathlib import Path


class ProductionLockTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.job = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def _api(self):
        try:
            from tiktok_remix.locks import (
                affected_locks, invalidate_locks, publish_lock, validate_lock_chain,
            )
        except ImportError:
            self.fail("production lock API is missing")
        return affected_locks, invalidate_locks, publish_lock, validate_lock_chain

    def _asset(self, relative: str, content: bytes = b"asset") -> dict:
        path = self.job / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return {
            "path": relative,
            "sha256": hashlib.sha256(content).hexdigest(),
        }

    def _content_payload(self) -> dict:
        return {
            "approval_ref": "approval_gate_03",
            "sources": {
                name: self._asset(f"inputs/{name}.json", name.encode())
                for name in (
                    "product_facts", "claim_policy", "selection", "script",
                    "scene_plan", "creative_intent",
                )
            },
        }

    def _audio_payload(self, content_sha: str) -> dict:
        voices = []
        for index in range(1, 4):
            wav = self._asset(f"audio/voice_{index}.wav", f"voice-{index}".encode())
            words = self._asset(f"audio/voice_{index}_words.json", b"[]")
            voices.append({
                "slot_id": f"slot_{index:03d}", "voice_id": f"voice_{index}",
                "file": wav["path"], "sha256": wav["sha256"],
                "word_timings_file": words["path"],
                "word_timings_sha256": words["sha256"], "qa_status": "passed",
            })
        music = self._asset("audio/music.mp3", b"music")
        sfx = self._asset("audio/hook.wav", b"sfx")
        return {
            "approval_ref": "approval_gate_04",
            "content_lock_sha256": content_sha,
            "voices": voices,
            "approved_voice_id": "voice_2",
            "music": {
                **music, "mode": "licensed_bgm", "license_status": "commercial_use_confirmed",
            },
            "sfx": [{
                **sfx, "asset_id": "sfx_hook", "kind": "impact",
                "license_status": "commercial_use_confirmed",
            }],
        }

    def _packaging_payload(self, audio_sha: str) -> dict:
        edit = self._asset("artifacts/06_edit/edit_decisions.json", b"edit")
        base = {"scene_id": "scene_001", "start_us": 0, "end_us": 1_000_000}
        return {
            "approval_ref": "approval_gate_05",
            "audio_lock_sha256": audio_sha,
            "edit_decisions": edit,
            "operations": {
                "caption": [{**base, "preset_id": "caption_word_highlight"}],
                "sticker": [{**base, "preset_id": "sticker_product"}],
                "effect": [{**base, "effect_id": "effect_product_focus"}],
                "transition": [{**base, "transition_id": "transition_hard_cut"}],
                "sfx": [{
                    **base, "asset_id": "sfx_hook", "asset_sha256": "a" * 64,
                    "license_status": "commercial_use_confirmed",
                }],
                "bgm": [{
                    **base, "asset_id": "music_001", "asset_sha256": "b" * 64,
                    "license_status": "commercial_use_confirmed",
                }],
            },
        }

    def test_publishes_hash_bound_lock_chain_and_rejects_mutation(self):
        _, _, publish_lock, validate_lock_chain = self._api()

        content_path = publish_lock(self.job, "content", self._content_payload())
        content_sha = hashlib.sha256(content_path.read_bytes()).hexdigest()
        audio_path = publish_lock(self.job, "audio", self._audio_payload(content_sha))
        audio_sha = hashlib.sha256(audio_path.read_bytes()).hexdigest()
        packaging_path = publish_lock(self.job, "packaging", self._packaging_payload(audio_sha))
        packaging_sha = hashlib.sha256(packaging_path.read_bytes()).hexdigest()
        video = self._asset("delivery/final.mp4", b"video")
        manifest = self._asset("delivery/manifest.json", b"manifest")
        delivery_path = publish_lock(self.job, "delivery", {
            "approval_ref": "approval_gate_06",
            "packaging_lock_sha256": packaging_sha,
            "final_video": video,
            "delivery_manifest": manifest,
            "native_editor": {"required": False, "status": "not_run"},
        })

        self.assertTrue(delivery_path.is_file())
        self.assertEqual(validate_lock_chain(self.job), [])
        with self.assertRaisesRegex(ValueError, "immutable"):
            changed = self._content_payload()
            changed["approval_ref"] = "approval_changed"
            publish_lock(self.job, "content", changed)

    def test_audio_lock_requires_three_real_voices_and_licensed_audio(self):
        _, _, publish_lock, _ = self._api()
        content = publish_lock(self.job, "content", self._content_payload())
        content_sha = hashlib.sha256(content.read_bytes()).hexdigest()
        payload = self._audio_payload(content_sha)
        payload["voices"] = payload["voices"][:2]
        with self.assertRaisesRegex(ValueError, "exactly three"):
            publish_lock(self.job, "audio", payload)

        payload = self._audio_payload(content_sha)
        payload["music"]["license_status"] = "unknown"
        with self.assertRaisesRegex(ValueError, "licensed BGM"):
            publish_lock(self.job, "audio", payload)

        payload = self._audio_payload(content_sha)
        payload["sfx"][0]["kind"] = "placeholder_silence"
        with self.assertRaisesRegex(ValueError, "real licensed SFX"):
            publish_lock(self.job, "audio", payload)

    def test_packaging_lock_requires_every_standard_operation(self):
        _, _, publish_lock, _ = self._api()
        content = publish_lock(self.job, "content", self._content_payload())
        audio = publish_lock(
            self.job, "audio",
            self._audio_payload(hashlib.sha256(content.read_bytes()).hexdigest()),
        )
        payload = self._packaging_payload(hashlib.sha256(audio.read_bytes()).hexdigest())
        payload["operations"]["sticker"] = []
        with self.assertRaisesRegex(ValueError, "sticker operations"):
            publish_lock(self.job, "packaging", payload)

    def test_change_impact_matrix_is_directional(self):
        affected_locks, _, _, _ = self._api()

        self.assertEqual(
            affected_locks({"script"}),
            ("content", "audio", "packaging", "delivery"),
        )
        self.assertEqual(
            affected_locks({"music"}),
            ("audio", "packaging", "delivery"),
        )
        self.assertEqual(
            affected_locks({"caption_style"}),
            ("packaging", "delivery"),
        )
        self.assertEqual(affected_locks({"review_ui", "cache"}), ())

    def test_invalidation_archives_only_affected_downstream_locks(self):
        _, invalidate_locks, publish_lock, _ = self._api()
        content = publish_lock(self.job, "content", self._content_payload())
        audio = publish_lock(
            self.job, "audio",
            self._audio_payload(hashlib.sha256(content.read_bytes()).hexdigest()),
        )
        publish_lock(
            self.job, "packaging",
            self._packaging_payload(hashlib.sha256(audio.read_bytes()).hexdigest()),
        )

        result = invalidate_locks(self.job, {"music"})

        self.assertEqual(result["invalidated"], ["audio", "packaging"])
        self.assertTrue(content.is_file())
        self.assertFalse((self.job / "state/locks/audio.json").exists())
        self.assertFalse((self.job / "state/locks/packaging.json").exists())
        self.assertEqual(len(list((self.job / "state/lock-history").glob("audio-*.json"))), 1)


if __name__ == "__main__":
    unittest.main()
