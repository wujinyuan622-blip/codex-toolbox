import json
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import test_audio as audio_tests

from tiktok_remix.audio import sha256_file
from tiktok_remix.framework import schema_matches
from tiktok_remix.multi_voice import (
    build_audio_handoff,
    check_multi_voice,
    load_validated_audio_handoff,
    write_multi_voice_evidence,
)


ROOT = Path(__file__).parents[1]


class MultiVoiceManualReviewTests(audio_tests._MultiVoiceChildFixture, unittest.TestCase):
    _run = audio_tests.MultiVoiceCheckTests._run
    _add_voice = audio_tests.MultiVoiceCheckTests._add_voice
    _planned_batch_with_fallbacks = audio_tests.MultiVoiceCheckTests._planned_batch_with_fallbacks
    _seed_successful_batch = audio_tests.MultiVoiceCheckTests._seed_successful_batch

    def setUp(self):
        super().setUp()
        self.script_path.write_text(json.dumps({
            "version": "1.0", "script_id": "script_001", "approved": True,
            "target_duration": 30.0,
            "segments": [
                {"segment_id": "seg_001", "text": "Hook text.", "role": "Hook", "material_category": "Hook"},
                {"segment_id": "seg_002", "text": "Product text.", "role": "Product", "material_category": "Product"},
                {"segment_id": "seg_003", "text": "CTA text.", "role": "CTA", "material_category": "Product"},
            ],
        }), encoding="utf-8")
        self.rewrite_plan()

    def _patched(self):
        return (
            patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path),
            patch("tiktok_remix.multi_voice.check_audio", return_value=[]),
        )

    def _write(self):
        catalog, check = self._patched()
        with catalog, check:
            return write_multi_voice_evidence(self.batch)

    def _check(self):
        catalog, check = self._patched()
        with catalog, check:
            return check_multi_voice(self.batch)

    def _build(self):
        catalog, check = self._patched()
        with catalog, check:
            return build_audio_handoff(self.batch)

    def _mark_manual_reviews(self, state):
        slot = state["slots"][0]
        child = self.batch / slot["child_job"]
        words_path = child / "audio/word_timings.json"
        words = json.loads(words_path.read_text())
        words["version"] = "1.1"
        reviews = (
            ("manual_review_required", "es_short_function_word_low_confidence"),
            ("manual_review_required", "gypsophila_pronunciation"),
            ("passed", None),
        )
        for word, (status, code) in zip(words["words"], reviews):
            word["review_status"] = status
            word["review_code"] = code
        words_path.write_text(json.dumps(words), encoding="utf-8")
        prepared_path = child / "audio/prepared/state.json"
        prepared = json.loads(prepared_path.read_text())
        prepared["prepared_sha256"]["word_timings.json"] = sha256_file(words_path)
        prepared_path.write_text(json.dumps(prepared), encoding="utf-8")

    def _decision(self, matrix, *, version="1.1", acknowledgements=None):
        decision = {
            "version": version, "decision": "approved",
            "target_count": matrix["target_count"], "user_wording": "approved",
            "review_date": "2026-08-14", "plan_sha256": matrix["plan_sha256"],
            "technical_matrix_sha256": sha256_file(self.batch / "audio/technical_matrix.json"),
            "voices": [
                {"slot_id": row["slot_id"], "voice_id": row["voice_id"],
                 "voice_sha256": row["formal_sha256"]["voice"]}
                for row in matrix["rows"]
            ],
            "evidence_refs": ["reviews/gate_04/index.html"],
        }
        if version == "1.1":
            decision["manual_review_acknowledgements"] = (
                self._acknowledgements(matrix) if acknowledgements is None else acknowledgements
            )
        return decision

    @staticmethod
    def _acknowledgements(matrix):
        return [
            {
                "slot_id": row["slot_id"], "voice_id": row["voice_id"],
                "word_index": item["word_index"], "code": item["code"], "heard": True,
            }
            for row in matrix["rows"]
            for item in row["manual_review"]["items"]
        ]

    def test_matrix_and_gate4_page_present_both_manual_review_groups_with_segment_audio(self):
        _, state = self._seed_successful_batch()
        self._mark_manual_reviews(state)

        matrix = self._write()["technical_matrix"]
        row = matrix["rows"][0]
        page = (self.batch / "reviews/gate_04/index.html").read_text()

        self.assertEqual(matrix["version"], "1.1")
        schema = json.loads((ROOT / "schemas/technical-matrix.schema.json").read_text())
        self.assertTrue(schema_matches(matrix, schema))
        missing_review = json.loads(json.dumps(matrix))
        missing_review["rows"][0].pop("manual_review")
        self.assertFalse(schema_matches(missing_review, schema))
        self.assertEqual(row["manual_review"]["status"], "manual_review_required")
        self.assertEqual(
            [item["code"] for item in row["manual_review"]["items"]],
            ["es_short_function_word_low_confidence", "gypsophila_pronunciation"],
        )
        self.assertTrue(all(
            other["manual_review"] == {"status": "not_required", "items": []}
            for other in matrix["rows"][1:]
        ))
        self.assertIn("功能词低分人工复核", page)
        self.assertIn("品牌发音人工复核", page)
        self.assertIn(f'../../{row["child_job"]}/audio/segments/seg_001.wav', page)
        self.assertIn(f'../../{row["child_job"]}/audio/segments/seg_002.wav', page)

    def test_approved_manual_reviews_require_exact_heard_acknowledgements_in_check_and_handoff(self):
        _, state = self._seed_successful_batch()
        self._mark_manual_reviews(state)
        matrix = self._write()["technical_matrix"]
        decision_path = self.batch / "reviews/gate_04/decision.json"
        decision_path.write_text(
            json.dumps(self._decision(matrix, version="1.0")), encoding="utf-8",
        )
        self.assertIn("manual review acknowledgements", "\n".join(self._check()))
        with self.assertRaisesRegex(ValueError, "manual review acknowledgements"):
            self._build()

        decision = self._decision(matrix)
        decision_path.write_text(json.dumps(decision), encoding="utf-8")

        self.assertEqual(self._check(), [])
        handoff = self._build()

        decision["manual_review_acknowledgements"].pop()
        decision_path.write_text(json.dumps(decision), encoding="utf-8")
        handoff["gate4_decision_sha256"] = sha256_file(decision_path)
        (self.batch / "audio/audio_handoff.json").write_text(json.dumps(handoff), encoding="utf-8")

        self.assertIn("manual review acknowledgements", "\n".join(self._check()))
        with self.assertRaisesRegex(ValueError, "manual review acknowledgements"):
            self._build()
        with patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path), self.assertRaisesRegex(
            ValueError, "manual review acknowledgements",
        ):
            load_validated_audio_handoff(self.batch)

    def test_no_warning_v1_decision_remains_compatible_and_nonapproval_v11_may_acknowledge_nothing(self):
        self._seed_successful_batch()
        matrix = self._write()["technical_matrix"]
        self.assertTrue(all(
            row["manual_review"] == {"status": "not_required", "items": []}
            for row in matrix["rows"]
        ))
        decision_path = self.batch / "reviews/gate_04/decision.json"
        decision_path.write_text(json.dumps(self._decision(matrix, version="1.0")), encoding="utf-8")

        self.assertEqual(self._check(), [])
        self.assertEqual(self._build()["status"], "ready")

        schema = json.loads((ROOT / "schemas/multi-voice-gate4-decision.schema.json").read_text())
        rejected = self._decision(matrix, acknowledgements=[])
        rejected["decision"] = "changes_requested"
        self.assertTrue(schema_matches(rejected, schema))


if __name__ == "__main__":
    unittest.main()
