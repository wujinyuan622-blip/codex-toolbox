import copy
import importlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from tiktok_remix.framework import schema_matches, sha256_path
from tiktok_remix.io import atomic_write_json


ROOT = Path(__file__).parents[1]
EXPECTED_ASSETS = {
    "sfx_vocal_pain_scream_male_0548": "df3215f1634625a0dc950580ba3c5996615de60f4b1c94c2f47a41ff0b7427b5",
    "sfx_vocal_sigh_male_0549": "b6c60b61447b299a15a398b6a9bf5285082e232b493a138c3f5644a70eae8110",
    "sfx_vocal_comic_reaction_male_0550": "79f317390a1327065ce1faa1960f2b6ceed4754329a55356e8d093dabad1044c",
    "sfx_vocal_gasp_female_0552": "08c5355f147360ab317ea6c22e2e49552c28c2f90d9c339b64fd82f95c0c3e4f",
    "sfx_vocal_sigh_female_0553": "e0d3b335d0351c54bbfb0626a77bb12cd74a8ee2f23d07c367966a876cf75ea9",
    "sfx_music_comic_transition_0541": "a56a1504ebd464a7d3dc44fee6e35c7aeb8e5567c6eb9ccf6fb83ca37dd71290",
    "sfx_ui_bright_chime_0547": "9e3b5168b20c8a93835e5d0297c98a53db4eda74f1e6979ecab5cde1219b8de1",
    "sfx_ui_notification_chime_0554": "21f6fd673b99e573c65dc91c0a729d6b020d5e2ba2f0bc6fa06218c2178c6d75",
    "sfx_crowd_applause_cheer_0540": "79904f5e4fa846d6d60121ba8e8624816bf531bab78b9b956bb85198ffbe9fcd",
    "sfx_music_negative_trombone_0542": "927b4929fff317ee27648125bdab41c0c2ccde96f8c875354ed8e0e53066c580",
    "sfx_music_soft_keyboard_0555": "d716534aa5a584e3c50eb04d1a499d49479c2ced2c508c75f305cb6bf60171ef",
    "sfx_ui_electronic_notification_0556": "6cfb4a852c4196fb29cdb8a655f5912f02a662ad4e4733a29104761001aee247",
}


class SfxCatalogTests(unittest.TestCase):
    def _runtime(self):
        spec = importlib.util.find_spec("tiktok_remix.sfx_packaging")
        self.assertIsNotNone(spec, "SFX packaging runtime is missing")
        return importlib.import_module("tiktok_remix.sfx_packaging")

    def _catalog(self):
        runtime = self._runtime()
        return runtime, json.loads(runtime.SFX_CATALOG_PATH.read_text(encoding="utf-8"))

    def test_catalog_contains_only_the_twelve_approved_source_bytes(self):
        runtime, catalog = self._catalog()
        self.assertEqual(catalog["catalog_id"], "tiktok_sfx_packaging_v1")
        self.assertEqual(
            {item["asset_id"]: item["sha256"] for item in catalog["assets"]},
            EXPECTED_ASSETS,
        )
        self.assertTrue(schema_matches(
            catalog,
            json.loads((ROOT / "schemas/sfx-preset-catalog.schema.json").read_text()),
        ))
        for item in catalog["assets"]:
            asset = runtime.SFX_CATALOG_PATH.parent / item["file"]
            self.assertTrue(asset.is_file())
            self.assertEqual(sha256_path(asset), item["sha256"])
            self.assertTrue(item["production_eligible"])

    def test_loader_rejects_duplicate_id_unknown_family_and_unsafe_path(self):
        runtime, catalog = self._catalog()
        duplicate = copy.deepcopy(catalog)
        duplicate["assets"][1]["asset_id"] = duplicate["assets"][0]["asset_id"]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            runtime.load_sfx_catalog(duplicate)

        unknown_family = copy.deepcopy(catalog)
        unknown_family["assets"][0]["family"] = "impact"
        with self.assertRaises(ValueError):
            runtime.load_sfx_catalog(unknown_family)

        for unsafe in ("/tmp/a.mp3", "../a.mp3", "vocal/../../a.mp3"):
            unsafe_path = copy.deepcopy(catalog)
            unsafe_path["assets"][0]["file"] = unsafe
            with self.subTest(path=unsafe), self.assertRaises(ValueError):
                runtime.load_sfx_catalog(unsafe_path)

    def test_loader_rejects_wrong_hash_empty_cues_and_unconfirmed_license(self):
        runtime, catalog = self._catalog()
        wrong_hash = copy.deepcopy(catalog)
        wrong_hash["assets"][0]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "hash"):
            runtime.load_sfx_catalog(wrong_hash)

        empty_cues = copy.deepcopy(catalog)
        empty_cues["assets"][0]["compatible_cues"] = []
        with self.assertRaises(ValueError):
            runtime.load_sfx_catalog(empty_cues)

        unconfirmed = copy.deepcopy(catalog)
        unconfirmed["assets"][0]["license_status"] = "unknown"
        unconfirmed["assets"][0]["production_eligible"] = False
        with self.assertRaisesRegex(ValueError, "production"):
            runtime.load_sfx_catalog(unconfirmed)


class SfxPlanningTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.job = Path(self.temporary_directory.name)
        (self.job / "artifacts/04_scene_plan").mkdir(parents=True)

    def tearDown(self):
        self.temporary_directory.cleanup()

    def _runtime(self, *names):
        runtime = importlib.import_module("tiktok_remix.sfx_packaging")
        for name in names:
            self.assertTrue(hasattr(runtime, name), f"missing SFX runtime function: {name}")
        return runtime

    @staticmethod
    def _event(reference, cue, at_us, scene_id=None, source="dynamic_packaging"):
        return {
            "variant_id": "version_001", "scene_id": scene_id or reference,
            "event_source": source, "event_ref": reference,
            "cue_id": cue, "at_us": at_us, "priority": 0,
        }

    def test_collection_merges_one_formal_event_using_explicit_source_priority(self):
        atomic_write_json(self.job / "artifacts/04_scene_plan/creative_intent.json", {
            "intents": [{
                "variant_id": "video_001", "scene_id": "scene_001",
                "timeline_range": {"start_us": 1_000_000, "end_us": 2_000_000},
                "sfx": {"enabled": True, "cue_id": "product_reveal_chime", "at_us": 1_000_000},
            }],
        })
        atomic_write_json(self.job / "artifacts/04_scene_plan/scene_plan.json", {
            "scenes": [{
                "scene_id": "scene_001", "sound_anchor": {
                    "kind": "SFX", "cue": "product_reveal_chime", "at_us": 1_000_000,
                },
            }],
        })
        packaging = {
            "selected_variant_id": "version_001",
            "variants": [{"variant_id": "version_001"}],
            "dynamic_packaging": {"decisions": [{
                "variant_id": "version_001", "scene_id": "scene_001",
                "event_type": "product_emphasis", "execution_status": "selected",
                "sfx_cue": {"cue_id": "product_reveal_chime", "at_us": 1_000_000},
            }]},
            "transition_motion": {"decisions": [{
                "variant_id": "version_001", "anchor_id": "cut_001",
                "anchor_us": 2_000_000, "state": "selected", "sfx_cue": "whoosh_horizontal",
            }]},
        }
        runtime = self._runtime("collect_sfx_events")

        events = runtime.collect_sfx_events(self.job, packaging)

        self.assertEqual(len(events), 2)
        merged = next(item for item in events if item["at_us"] == 1_000_000)
        self.assertEqual(merged["event_source"], "dynamic_packaging")
        self.assertEqual(merged["event_ref"], "dynamic:version_001:scene_001:product_emphasis")

    def test_collection_merges_shared_time_anchor_across_scene_and_transition_ids(self):
        packaging = {
            "selected_variant_id": "version_001",
            "variants": [{"variant_id": "version_001"}],
            "dynamic_packaging": {"decisions": [{
                "variant_id": "version_001", "scene_id": "scene_reveal",
                "event_type": "product_emphasis", "execution_status": "selected",
                "sfx_cue": {"cue_id": "product_reveal_chime", "at_us": 1_000_000},
            }]},
            "transition_motion": {"decisions": [{
                "variant_id": "version_001", "anchor_id": "cut_after_reveal",
                "anchor_us": 1_000_000, "state": "selected",
                "sfx_cue": "product_reveal_chime",
            }]},
        }

        events = self._runtime("collect_sfx_events").collect_sfx_events(self.job, packaging)

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_source"], "dynamic_packaging")
        self.assertEqual(events[0]["event_ref"], "dynamic:version_001:scene_reveal:product_emphasis")

    def test_collection_resolves_same_anchor_cue_conflict_by_source_priority(self):
        packaging = {
            "selected_variant_id": "version_001",
            "variants": [{"variant_id": "version_001"}],
            "dynamic_packaging": {"decisions": [{
                "variant_id": "version_001", "scene_id": "shared_anchor",
                "event_type": "product_emphasis", "execution_status": "selected",
                "sfx_cue": {"cue_id": "product_reveal_chime", "at_us": 1_000_000},
            }]},
            "transition_motion": {"decisions": [{
                "variant_id": "version_001", "anchor_id": "shared_anchor",
                "anchor_us": 1_000_000, "state": "selected",
                "sfx_cue": "whoosh_horizontal",
            }]},
        }

        events = self._runtime("collect_sfx_events").collect_sfx_events(self.job, packaging)

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["cue_id"], "product_reveal_chime")
        self.assertEqual(events[0]["event_source"], "dynamic_packaging")

    def test_planner_never_substitutes_unmatched_tap_or_whoosh(self):
        runtime = self._runtime("plan_sfx_events")

        decisions = runtime.plan_sfx_events([
            self._event("tap", "ui.tap", 1_000_000),
            self._event("whoosh", "whoosh_horizontal", 2_000_000),
        ], runtime.load_sfx_catalog(), seed=7, duration_us=5_000_000, voice_intervals=[])

        self.assertEqual([item["state"] for item in decisions], ["unmatched", "unmatched"])
        self.assertEqual([item["asset_id"] for item in decisions], [None, None])

    def test_planner_enforces_voice_spacing_scene_density_and_asset_limits(self):
        runtime = self._runtime("plan_sfx_events")

        events = [
            self._event("voice", "pain_reaction", 100_000, "scene_voice"),
            self._event("one", "product_reveal_chime", 1_200_000, "scene_one"),
            self._event("same_scene", "positive_chime", 2_000_000, "scene_one"),
            self._event("two", "product_reveal_chime", 2_100_000, "scene_two"),
            self._event("asset_limit", "product_reveal_chime", 3_000_000, "scene_three"),
            self._event("three", "cta_notification", 4_000_000, "scene_four"),
            self._event("four", "negative_sting", 5_000_000, "scene_five"),
            self._event("five", "soft_emphasis", 6_000_000, "scene_six"),
            self._event("video_limit", "celebration", 7_000_000, "scene_seven"),
        ]
        decisions = runtime.plan_sfx_events(
            events, runtime.load_sfx_catalog(), seed=5, duration_us=10_000_000,
            voice_intervals=[(0, 1_000_000)],
        )
        by_ref = {item["event_ref"]: item for item in decisions}

        self.assertEqual(by_ref["voice"]["reason"], "vocal_overlaps_voice")
        self.assertEqual(by_ref["same_scene"]["reason"], "scene_limit")
        self.assertEqual(by_ref["asset_limit"]["reason"], "asset_limit")
        self.assertEqual(by_ref["video_limit"]["reason"], "video_limit")
        self.assertEqual(sum(item["state"] == "selected" for item in decisions), 5)
        selected = [item for item in decisions if item["state"] == "selected"]
        self.assertTrue(all(
            right["at_us"] - left["at_us"] >= 750_000
            for left, right in zip(selected, selected[1:])
        ))

    def test_planner_is_byte_stable_and_seed_only_rotates_eligible_assets(self):
        runtime = self._runtime("plan_sfx_events")

        events = [self._event("fatigue", "fatigue_reaction", 1_000_000)]
        catalog = runtime.load_sfx_catalog()
        first = runtime.plan_sfx_events(events, catalog, seed=10, duration_us=3_000_000, voice_intervals=[])
        repeated = runtime.plan_sfx_events(events, catalog, seed=10, duration_us=3_000_000, voice_intervals=[])
        rotated = runtime.plan_sfx_events(events, catalog, seed=11, duration_us=3_000_000, voice_intervals=[])

        self.assertEqual(
            json.dumps(first, sort_keys=True, separators=(",", ":")),
            json.dumps(repeated, sort_keys=True, separators=(",", ":")),
        )
        self.assertNotEqual(first[0]["asset_id"], rotated[0]["asset_id"])
        eligible = {
            item["asset_id"] for item in catalog["assets"]
            if "fatigue_reaction" in item["compatible_cues"]
        }
        self.assertIn(rotated[0]["asset_id"], eligible)


if __name__ == "__main__":
    unittest.main()
