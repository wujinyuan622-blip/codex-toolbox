import copy
import json
import unittest
from pathlib import Path

from tiktok_remix.audio import _formal_word_timing_errors, _strict_word_timings
from tiktok_remix.framework import schema_matches


ROOT = Path(__file__).parents[1]
TIMINGS = [{"segment_id": "seg_001", "start_us": 0, "end_us": 5_000_000}]


def script(text):
    return {"segments": [{"segment_id": "seg_001", "text": text}]}


def aligned(*words):
    return {
        "words": [
            {
                "word": word,
                "start": index * 0.5,
                "end": index * 0.5 + 0.4,
                "score": score,
            }
            for index, (word, score) in enumerate(words)
        ]
    }


class ManualWordReviewTests(unittest.TestCase):
    def test_schema_requires_version_1_1_review_contract(self):
        schema = json.loads(
            (ROOT / "schemas/word-timings.schema.json").read_text(encoding="utf-8")
        )
        word = schema["$defs"]["word_1_1"]

        self.assertEqual(word["properties"]["confidence"]["minimum"], 0)
        self.assertEqual(
            {"review_status", "review_code"}, set(word["required"])
            - {"word_index", "segment_id", "text", "start_us", "end_us", "confidence"},
        )
        self.assertEqual(
            set(word["properties"]["review_code"]["enum"]),
            {None, "es_short_function_word_low_confidence", "gypsophila_pronunciation"},
        )

    def test_schema_keeps_high_confidence_version_1_0_compatible(self):
        schema = json.loads(
            (ROOT / "schemas/word-timings.schema.json").read_text(encoding="utf-8")
        )
        legacy = {
            "version": "1.0",
            "method": "whisperx",
            "formal_export_allowed": True,
            "audio_sha256": "a" * 64,
            "script_sha256": "b" * 64,
            "language": "en",
            "words": [{
                "word_index": 0,
                "segment_id": "seg_001",
                "text": "legacy",
                "start_us": 0,
                "end_us": 400_000,
                "confidence": 0.9,
            }],
        }

        self.assertTrue(schema_matches(legacy, schema))
        legacy["words"][0]["confidence"] = 0.49
        self.assertFalse(schema_matches(legacy, schema))

    def test_spanish_unicode_and_closed_low_confidence_whitelist(self):
        words = _strict_word_timings(
            script("niña y café en té de sol con luz"),
            TIMINGS,
            aligned(
                ("niña", 0.9), ("y", 0.1), ("café", 0.9), ("en", 0.2),
                ("té", 0.9), ("de", 0.3), ("sol", 0.9), ("con", 0.4), ("luz", 0.9),
            ),
            0.5,
            "es",
        )

        self.assertEqual([word["text"] for word in words], ["niña", "y", "café", "en", "té", "de", "sol", "con", "luz"])
        self.assertEqual(
            [(words[index]["review_status"], words[index]["review_code"]) for index in (1, 3, 5, 7)],
            [("manual_review_required", "es_short_function_word_low_confidence")] * 4,
        )
        with self.assertRaisesRegex(ValueError, "^WhisperX word confidence below minimum$"):
            _strict_word_timings(script("la"), TIMINGS, aligned(("la", 0.49)), 0.5, "es")

    def test_gypsophila_always_requires_pronunciation_review(self):
        for score in (0.0, 1.0):
            with self.subTest(score=score):
                word = _strict_word_timings(
                    script("Gypsophila"), TIMINGS, aligned(("gypsophila", score)), 0.5, "en",
                )[0]
                self.assertEqual(word["review_status"], "manual_review_required")
                self.assertEqual(word["review_code"], "gypsophila_pronunciation")

    def test_formal_validation_recomputes_review_metadata(self):
        words = _strict_word_timings(
            script("y Gypsophila claro"), TIMINGS,
            aligned(("y", 0.2), ("gypsophila", 0.9), ("claro", 0.9)), 0.5, "es",
        )
        document = {
            "version": "1.1",
            "method": "whisperx",
            "formal_export_allowed": True,
            "audio_sha256": "a" * 64,
            "script_sha256": "b" * 64,
            "language": "es",
            "words": words,
        }
        self.assertTrue(schema_matches(
            document,
            json.loads((ROOT / "schemas/word-timings.schema.json").read_text(encoding="utf-8")),
        ))
        self.assertEqual(
            _formal_word_timing_errors(
                document, script("y Gypsophila claro"), TIMINGS, 0.5,
                "a" * 64, "b" * 64, "es",
            ),
            [],
        )

        forged = copy.deepcopy(document)
        forged["words"][0].update(review_status="passed", review_code=None)
        self.assertIn(
            "word timing review metadata mismatch",
            _formal_word_timing_errors(
                forged, script("y Gypsophila claro"), TIMINGS, 0.5,
                "a" * 64, "b" * 64, "es",
            ),
        )


if __name__ == "__main__":
    unittest.main()
