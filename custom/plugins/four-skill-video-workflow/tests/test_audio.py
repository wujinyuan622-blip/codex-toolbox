import hashlib
import inspect
import io
import json
import importlib.util
import errno
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tiktok_remix.multi_voice import (
    build_audio_handoff,
    check_multi_voice,
    load_validated_audio_handoff,
    plan_multi_voice,
    run_multi_voice,
    write_multi_voice_evidence,
)
from tiktok_remix.audio import (
    _adaptive_delivery_plan,
    _delivery_policy,
    _delivery_timing_errors,
    _narration_fingerprint,
    _publish_group,
    assign_music,
    build_audio,
    build_tts_command,
    build_timing_records,
    check_audio,
    eligible_music,
    prepare_audio,
    render_srt,
    run_audio_stage,
    validate_audio_plan,
    validate_multi_voice_duration,
    sha256_file,
    write_audio_metadata,
)
from tiktok_remix.framework import init_job, schema_matches
from tiktok_remix.remixer import load_audio_variants
from tiktok_remix.review import _gate_four_audio
from tiktok_remix.workflow import _valid_outputs


ROOT = Path(__file__).parents[1]


def load_voice_catalog_module():
    path = ROOT / "skills/tiktok-audio-builder/code/voice_catalog.py"
    spec = importlib.util.spec_from_file_location("voice_catalog", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SCRIPT = {
    "version": "1.0",
    "script_id": "script_001",
    "approved": True,
    "target_duration": 3.2,
    "segments": [
        {
            "segment_id": "seg_001",
            "text": "First line.",
            "material_category": "Hook",
            "target_duration": 1.2,
        },
        {
            "segment_id": "seg_002",
            "text": "Second line.",
            "material_category": "Demo",
            "target_duration": 2.0,
        },
    ],
}


def make_audio_job(root: Path, word_count: int, target_duration: float) -> Path:
    job_dir = root / "job"
    for name in ("scripts", "templates", "audio"):
        (job_dir / name).mkdir(parents=True, exist_ok=True)
    script = {
        "version": "1.0",
        "script_id": "script_001",
        "approved": True,
        "target_duration": target_duration,
        "segments": [
            {
                "segment_id": "seg_001",
                "text": " ".join(f"word{index}" for index in range(word_count)),
                "material_category": "Hook",
                "target_duration": target_duration,
            }
        ],
    }
    settings = {
        "tts": {
            "command": ["python", "-m", "mlx_audio.tts.generate"],
            "model": "model",
            "voice": "voice",
            "language": "en",
            "speed": 1.0,
        },
        "pause_ms": 120,
    }
    (job_dir / "scripts" / "script.json").write_text(json.dumps(script))
    (job_dir / "templates" / "audio.json").write_text(json.dumps(settings))
    return job_dir


def make_five_segment_audio_job(root: Path) -> Path:
    job_dir = make_audio_job(root, word_count=5, target_duration=30)
    script_path = job_dir / "scripts/script.json"
    script = json.loads(script_path.read_text())
    script["segments"] = [
        {
            "segment_id": f"seg_{index + 1:03d}",
            "text": f"word{index}",
            "material_category": "Hook",
            "target_duration": duration,
        }
        for index, duration in enumerate((4, 6, 7, 8, 5))
    ]
    script_path.write_text(json.dumps(script))
    settings_path = job_dir / "templates/audio.json"
    settings = json.loads(settings_path.read_text())
    settings.update({
        "delivery_reference": "explainer_165",
        "speed_min": 0.85,
        "speed_max": 1.20,
        "delivery": {
            "slot_policy": "adaptive_total",
            "target_duration_us": 30_000_000,
            "pause_profile": "balanced",
        },
    })
    settings_path.write_text(json.dumps(settings))
    return job_dir


def mock_loudnorm(command, output_i=-16.0, output_tp=-1.0):
    if command[0] != "ffmpeg" or "loudnorm" not in " ".join(command):
        return None
    payload = {
        "input_i": "-20.0",
        "input_tp": "-3.0",
        "input_lra": "4.0",
        "input_thresh": "-30.0",
        "target_offset": "0.0",
        "output_i": str(output_i),
        "output_tp": str(output_tp),
    }
    if command[-1] != "-":
        Path(command[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(command[-1]).write_bytes(b"normalized")
    return SimpleNamespace(stdout=json.dumps(payload))


def mock_alignment(command, words):
    if "--segments-json" not in command:
        return None
    Path(command[command.index("--output") + 1]).write_text(
        json.dumps({"words": words}), encoding="utf-8",
    )
    return SimpleNamespace(stdout="")


def valid_level_probe(_):
    return {"integrated_lufs": -16.0, "true_peak_db": -1.0}


def write_pcm_wav(path: Path, duration_us: int):
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(8000)
        stream.writeframes(b"\0\0" * round(duration_us * 8000 / 1_000_000))


def enable_alignment(job_dir: Path, wrapper=None):
    settings_path = job_dir / "templates/audio.json"
    settings = json.loads(settings_path.read_text())
    settings.update({
        "delivery_reference": "explainer_165",
        "alignment": {
            "command": [
                sys.executable,
                str(wrapper or ROOT / "skills/tiktok-audio-builder/code/whisperx_align.py"),
            ],
            "language": "en",
            "min_word_confidence": 0.5,
        },
    })
    settings_path.write_text(json.dumps(settings))
    return settings


def fake_audio_runner(command, **_):
    loudness = mock_loudnorm(command)
    if loudness:
        return loudness
    if "mlx_audio.tts.generate" in command:
        output = Path(command[command.index("--output_path") + 1])
        output.mkdir(parents=True, exist_ok=True)
        (output / "audio.wav").write_bytes(b"tts")
        return SimpleNamespace(stdout="")
    if command[0] == "ffprobe":
        duration = "37.0" if Path(command[-1]).name == "voice.wav" else "1.0"
        return SimpleNamespace(stdout=f'{{"format":{{"duration":"{duration}"}}}}')
    Path(command[-1]).parent.mkdir(parents=True, exist_ok=True)
    Path(command[-1]).write_bytes(b"wav")
    return SimpleNamespace(stdout="")


def duration_sensitive_runner(calls, duration_by_speed, voice_duration=None, evidence=None):
    generated_durations = {}
    file_durations = {}
    segment_durations = {}

    def duration(path):
        return file_durations[path] if path in file_durations else segment_durations[path.name]

    def runner(command, **_):
        calls.append(command)
        loudness = mock_loudnorm(command)
        if loudness:
            return loudness
        if "mlx_audio.tts.generate" in command:
            speed = float(command[command.index("--speed") + 1])
            output = Path(command[command.index("--output_path") + 1])
            output.mkdir(parents=True, exist_ok=True)
            (output / "audio.wav").write_bytes(b"tts")
            measured = duration_by_speed[speed]
            if isinstance(measured, list):
                measured = measured[int(output.name[-3:]) - 1]
            generated_durations[output] = measured
            return SimpleNamespace(stdout="")
        if command[0] == "ffprobe":
            return SimpleNamespace(
                stdout=json.dumps({"format": {"duration": str(duration(Path(command[-1])))}})
            )
        if command[0] == "ffmpeg":
            if "-f" in command and command[command.index("-f") + 1] == "concat":
                manifest = Path(command[command.index("-i") + 1])
                concat_items = manifest.read_text().splitlines()
                if evidence is not None:
                    evidence["concat_items"] = concat_items
                file_durations[Path(command[-1])] = (
                    voice_duration
                    if voice_duration is not None
                    else sum(
                        duration(Path(line[6:-1])) for line in concat_items
                    )
                )
            elif "-t" in command:
                padding_duration = float(command[command.index("-t") + 1])
                if evidence is not None:
                    evidence.setdefault("padding_durations", []).append(padding_duration)
                file_durations[Path(command[-1])] = padding_duration
            else:
                source = Path(command[command.index("-i") + 1])
                if source.parent in generated_durations:
                    file_durations[Path(command[-1])] = generated_durations[source.parent]
                    segment_durations[Path(command[-1]).name] = generated_durations[source.parent]
        Path(command[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(command[-1]).write_bytes(b"wav")
        return SimpleNamespace(stdout="")

    return runner


def real_wav_runner(calls, duration_by_speed):
    def runner(command, **kwargs):
        calls.append(command)
        if "mlx_audio.tts.generate" in command:
            speed = float(command[command.index("--speed") + 1])
            output = Path(command[command.index("--output_path") + 1])
            output.mkdir(parents=True, exist_ok=True)
            duration = duration_by_speed[speed]
            if isinstance(duration, list):
                duration = duration[int(output.name[-3:]) - 1]
            write_pcm_wav(output / "audio.wav", round(duration * 1_000_000))
            return SimpleNamespace(stdout="")
        if command[0] == "ffmpeg" and "loudnorm" in " ".join(command):
            if command[-1] != "-":
                shutil.copy2(command[command.index("-i") + 1], command[-1])
            return mock_loudnorm([*command[:-1], "-"])
        return subprocess.run(command, **kwargs)

    return runner


def loudness_runner(calls, output_i=-16.0, output_tp=-1.0):
    runner = duration_sensitive_runner(calls, {1.0: 10.0})

    def run(command, **kwargs):
        loudness = mock_loudnorm(command, output_i, output_tp)
        if loudness:
            calls.append(command)
            return loudness
        return runner(command, **kwargs)

    return run


def alignment_runner(words, *, raw=False, runner=None):
    runner = runner or duration_sensitive_runner([], {1.0: 1.1, 0.85: 1.8})

    def run(command, **kwargs):
        if raw and "--segments-json" in command:
            Path(command[command.index("--output") + 1]).write_text(words)
            return SimpleNamespace(stdout="")
        return mock_alignment(command, words) or runner(command, **kwargs)

    return run


def prepare_adaptive_formal_job(job_dir):
    enable_alignment(job_dir)
    prepare_audio(
        job_dir,
        runner=alignment_runner(
            [
                {"word": f"word{index}", "start": start, "end": end, "score": 0.9}
                for index, (start, end) in enumerate(
                    ((0.1, 3.3), (3.7, 7.6), (8.1, 14.7), (15.2, 22.1), (22.6, 29.6)),
                )
            ],
            runner=duration_sensitive_runner(
                [], {1.0: [3.4, 4.1, 6.875, 7.125, 7.3]}, voice_duration=30.0,
            ),
        ),
        binary_check=lambda _: None,
    )
    (job_dir / "audio/music_selection.json").write_text(
        json.dumps({"brief": {}, "rankings": []}),
    )
    build_audio(job_dir)


def adaptive_formal_probe(path):
    return 30.0 if path.name == "voice.wav" else {
        "seg_001.wav": 3.4, "seg_002.wav": 4.1, "seg_003.wav": 6.875,
        "seg_004.wav": 7.125, "seg_005.wav": 7.3,
    }[path.name]


class ContractTests(unittest.TestCase):
    def test_multi_voice_plan_schema_bounds_duration_without_capping_target_count(self):
        schema = json.loads(
            (ROOT / "schemas/multi-voice-plan.schema.json").read_text()
        )
        plan = {
            "schema_version": "1.0.0", "revision": 1, "mode": "multi_voice",
            "language": "a", "target_count": 3, "script_sha256": "a" * 64,
            "target_duration_us": 36_500_000,
            "selection": {
                "strategy": "auto_with_manual_override", "seed": 1,
                "locked_voice_ids": [], "excluded_voice_ids": [],
                "preferred_voice_ids": [],
            },
            "slot_profiles": ["crisp", "balanced", "warm"],
            "delivery": {
                "slot_policy": "adaptive_total", "speed_min": 0.85,
                "speed_max": 1.2, "max_attempts": 3,
            },
            "alignment": {
                "engine": "whisperx", "min_word_confidence": 0.5,
                "strict_word_order": True, "allow_estimated_fallback": False,
            },
            "music": {
                "selection_policy": "fixed", "track_id": "track_001",
                "sha256": "a" * 64,
            },
        }

        for duration_us in (30_000_000, 36_500_000, 50_000_000):
            with self.subTest(duration_us=duration_us):
                self.assertTrue(schema_matches(
                    dict(plan, target_duration_us=duration_us), schema,
                ))
        for duration_us in (29_999_999, 50_000_001, True, 36_500_000.0):
            with self.subTest(duration_us=duration_us):
                self.assertFalse(schema_matches(
                    dict(plan, target_duration_us=duration_us), schema,
                ))

    def test_multi_voice_duration_contract_accepts_only_approved_integer_microseconds(self):
        for duration_us in (30_000_000, 36_500_000, 50_000_000):
            with self.subTest(duration_us=duration_us):
                self.assertEqual(
                    validate_multi_voice_duration(duration_us), duration_us,
                )
        for duration_us in (29_999_999, 50_000_001, True, 36_500_000.0):
            with self.subTest(duration_us=duration_us):
                with self.assertRaisesRegex(ValueError, "multi-voice duration"):
                    validate_multi_voice_duration(duration_us)

    def test_word_timings_schema_is_strict_whisperx_only(self):
        schema = json.loads((ROOT / "schemas/word-timings.schema.json").read_text())

        document = schema["$defs"]["document"]
        self.assertFalse(document["additionalProperties"])
        self.assertEqual(
            set(document["required"]),
            {
                "version", "method", "formal_export_allowed",
                "audio_sha256", "script_sha256", "language", "words",
            },
        )
        self.assertEqual(document["properties"]["method"]["const"], "whisperx")
        self.assertIs(document["properties"]["formal_export_allowed"]["const"], True)
        word = schema["$defs"]["word_1_1"]
        self.assertFalse(word["additionalProperties"])
        self.assertEqual(
            set(word["required"]),
            {
                "word_index", "segment_id", "text", "start_us", "end_us",
                "confidence", "review_status", "review_code",
            },
        )

    def test_whisperx_wrapper_forces_approved_segments_without_transcription(self):
        wrapper_path = ROOT / "skills/tiktok-audio-builder/code/whisperx_align.py"
        spec = importlib.util.spec_from_file_location("whisperx_wrapper", wrapper_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        calls = {}

        def align(segments, model, metadata, audio, device, **kwargs):
            calls["align"] = (segments, model, metadata, audio, device, kwargs)
            return {
                "word_segments": [
                    {"word": "First", "start": 0.1, "end": 0.55, "score": 0.97},
                ]
            }

        fake_whisperx = SimpleNamespace(
            load_audio=lambda _: "audio-waveform",
            load_align_model=lambda **_: ("align-model", {"language": "en"}),
            align=align,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            audio = root / "voice.wav"
            segments = root / "timings.json"
            output = root / "alignment.json"
            audio.write_bytes(b"voice")
            segments.write_text(json.dumps({
                "segments": [
                    {
                        "segment_id": "seg_001",
                        "text": "First.",
                        "start_us": 0,
                        "end_us": 1_800_000,
                    }
                ],
            }))

            with patch.dict(sys.modules, {"whisperx": fake_whisperx}):
                module.main([
                    "--audio", str(audio),
                    "--segments-json", str(segments),
                    "--language", "en",
                    "--device", "cpu",
                    "--output", str(output),
                ])

            self.assertEqual(
                calls["align"][0],
                [{"text": "First.", "start": 0.0, "end": 1.8}],
            )
            self.assertEqual(calls["align"][1:5], (
                "align-model", {"language": "en"}, "audio-waveform", "cpu",
            ))
            self.assertEqual(
                json.loads(output.read_text()),
                {
                    "words": [
                        {"word": "First", "start": 0.1, "end": 0.55, "score": 0.97},
                    ]
                },
            )

    def test_whisperx_wrapper_requires_bound_microsecond_segments(self):
        wrapper_path = ROOT / "skills/tiktok-audio-builder/code/whisperx_align.py"
        spec = importlib.util.spec_from_file_location("whisperx_seconds", wrapper_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        fake_whisperx = SimpleNamespace(
            load_audio=lambda _: [],
            load_align_model=lambda **_: (object(), {}),
            align=lambda *_args, **_kwargs: {"word_segments": []},
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            segments = root / "timings.json"
            segments.write_text(json.dumps({
                "segments": [{
                    "text": "First", "start": 0.0, "end": 1.0,
                }],
            }))
            with patch.dict(sys.modules, {"whisperx": fake_whisperx}), self.assertRaises(
                KeyError,
            ):
                module.main([
                    "--audio", str(root / "voice.wav"),
                    "--segments-json", str(segments),
                    "--language", "en",
                    "--device", "cpu",
                    "--output", str(root / "words.json"),
                ])

    def test_timings_schema_exposes_integer_microsecond_clock(self):
        schema = json.loads(
            (Path(__file__).parents[1] / "schemas" / "timings.schema.json").read_text()
        )
        properties = schema["properties"]["segments"]["items"]["properties"]

        for name in ("start_us", "end_us", "duration_us"):
            self.assertEqual(properties[name]["type"], "integer")

        v2 = json.loads(
            (Path(__file__).parents[1] / "schemas" / "timings-v2.schema.json").read_text()
        )
        self.assertIn("duration_us", v2["required"])
        self.assertTrue(
            {"start_us", "end_us", "duration_us"}.issubset(
                v2["properties"]["segments"]["items"]["required"]
            )
        )
        self.assertFalse(
            v2["properties"]["segments"]["items"]["additionalProperties"]
        )

        audio_plan = json.loads(
            (Path(__file__).parents[1] / "schemas" / "audio-plan.schema.json").read_text()
        )
        manifest = json.loads(
            (Path(__file__).parents[1] / "schemas" / "asset-manifest.schema.json").read_text()
        )
        self.assertFalse(audio_plan["$defs"]["asset"]["additionalProperties"])
        self.assertFalse(manifest["properties"]["assets"]["items"]["additionalProperties"])


class _MultiVoiceFixture:
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.batch = Path(self.temporary.name) / "batch"
        (self.batch / "audio").mkdir(parents=True)
        (self.batch / "scripts").mkdir()
        asset_root = self.batch / "voices"
        asset_root.mkdir()
        voices = []
        for voice_id in (
            "af_heart", "af_bella", "af_kore", "af_nicole", "af_sarah", "af_sky",
        ):
            asset = asset_root / f"{voice_id}.safetensors"
            asset.write_bytes(voice_id.encode() * 100)
            voices.append({
                "voice_id": voice_id, "filename": f"voices/{voice_id}.safetensors",
                "asset_sha256": sha256_file(asset), "size_bytes": asset.stat().st_size,
                "language": "a", "status": "enabled", "upstream_labels": ["A"],
                "evidence_refs": ["VOICES.md#test"],
            })
        self.catalog_path = self.batch / "voice_catalog.json"
        self.catalog = {
            "version": "1.0", "asset_root": str(self.batch), "voices": voices,
        }
        self.catalog_path.write_text(json.dumps(self.catalog), encoding="utf-8")
        self.script_path = self.batch / "scripts/script.json"
        self.script_path.write_text(json.dumps({
            "version": "1.0", "approved": True, "target_duration": 30,
        }), encoding="utf-8")
        (self.batch / "templates").mkdir()
        self.parent_template = self.batch / "templates/audio.json"
        self.parent_template.write_text(json.dumps({
            "tts": {"voice": "parent_voice"},
            "delivery": {"pause_profile": "balanced"},
        }), encoding="utf-8")
        self.rewrite_plan()

    def tearDown(self):
        self.temporary.cleanup()

    def rewrite_plan(self, *, seed=20260813, **changes):
        plan = {
            "schema_version": "1.0.0", "revision": 1, "mode": "multi_voice",
            "language": "a", "target_count": 5, "script_sha256": sha256_file(self.script_path),
            "target_duration_us": 30_000_000,
            "selection": {
                "strategy": "auto_with_manual_override", "seed": seed,
                "locked_voice_ids": ["af_heart"], "excluded_voice_ids": ["af_nicole"],
                "preferred_voice_ids": ["af_bella"],
            },
            "slot_profiles": ["crisp", "balanced", "warm", "crisp", "balanced"],
            "delivery": {"slot_policy": "adaptive_total", "speed_min": 0.85, "speed_max": 1.2, "max_attempts": 3},
            "alignment": {"engine": "whisperx", "min_word_confidence": 0.5, "strict_word_order": True, "allow_estimated_fallback": False},
            "music": {"selection_policy": "fixed", "track_id": "track_001", "sha256": "a" * 64},
        }
        plan.update(changes)
        (self.batch / "audio/multi_voice_plan.json").write_text(json.dumps(plan), encoding="utf-8")

    def run_plan(self):
        with patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path):
            return plan_multi_voice(self.batch)


class MultiVoicePlanningTests(_MultiVoiceFixture, unittest.TestCase):
    def test_legacy_30_second_single_voice_plan_remains_compatible(self):
        self.rewrite_plan(
            target_count=1,
            slot_profiles=["balanced"],
            selection={
                "strategy": "auto_with_manual_override", "seed": 20260813,
                "locked_voice_ids": ["af_heart"], "excluded_voice_ids": [],
                "preferred_voice_ids": [],
            },
        )

        result = self.run_plan()

        self.assertEqual(result["target_duration_us"], 30_000_000)
        self.assertEqual(result["target_count"], 1)
        self.assertEqual([slot["slot_id"] for slot in result["slots"]], ["slot_001"])

    def test_plan_binds_v2_approved_duration(self):
        self.script_path.write_text(json.dumps({
            "version": "1.0", "approved": True,
            "target_duration_us": 36_500_000,
        }), encoding="utf-8")
        self.rewrite_plan(target_duration_us=36_500_000)
        self.assertEqual(self.run_plan()["target_duration_us"], 36_500_000)
        shutil.rmtree(self.batch / "audio/voices")

        self.rewrite_plan(target_duration_us=50_000_000)
        with self.assertRaisesRegex(ValueError, "approved script duration"):
            self.run_plan()

    def test_plan_requires_script_approval(self):
        self.script_path.write_text(json.dumps({
            "version": "1.0", "approved": False, "target_duration": 30,
        }), encoding="utf-8")
        self.rewrite_plan()

        with self.assertRaisesRegex(ValueError, "script is not approved"):
            self.run_plan()

    def test_plan_requires_explicit_approved_duration(self):
        self.script_path.write_text(json.dumps({
            "version": "1.0", "approved": True,
        }), encoding="utf-8")
        self.rewrite_plan()

        with self.assertRaisesRegex(ValueError, "approved script duration"):
            self.run_plan()

    def test_plan_rejects_conflicting_legacy_and_v2_script_durations(self):
        self.script_path.write_text(json.dumps({
            "version": "1.0", "approved": True,
            "target_duration": 36.5,
            "target_duration_us": 36_500_000,
        }), encoding="utf-8")
        self.rewrite_plan(target_duration_us=36_500_000)
        self.assertEqual(self.run_plan()["target_duration_us"], 36_500_000)
        shutil.rmtree(self.batch / "audio/voices")

        self.script_path.write_text(json.dumps({
            "version": "1.0", "approved": True,
            "target_duration": 30,
            "target_duration_us": 36_500_000,
        }), encoding="utf-8")
        self.rewrite_plan(target_duration_us=30_000_000)

        with self.assertRaisesRegex(ValueError, "approved script duration"):
            self.run_plan()

    def test_plan_accepts_approved_dynamic_durations_and_rejects_script_mismatch(self):
        for duration_us in (36_500_000, 50_000_000):
            with self.subTest(duration_us=duration_us):
                self.script_path.write_text(json.dumps({
                    "version": "1.0", "approved": True,
                    "target_duration": duration_us / 1_000_000,
                }), encoding="utf-8")
                self.rewrite_plan(target_duration_us=duration_us)
                result = self.run_plan()
                self.assertEqual(result["target_duration_us"], duration_us)
                shutil.rmtree(self.batch / "audio/voices")

        self.script_path.write_text(json.dumps({
            "version": "1.0", "approved": True, "target_duration": 30,
        }), encoding="utf-8")
        self.rewrite_plan(target_duration_us=36_500_000)
        with self.assertRaisesRegex(ValueError, "approved script duration"):
            self.run_plan()

    def test_plan_honors_explicit_positive_target_count(self):
        self.rewrite_plan(
            target_count=3,
            slot_profiles=["crisp", "balanced", "warm"],
        )

        result = self.run_plan()

        self.assertEqual(result["target_count"], 3)
        self.assertEqual(len(result["slots"]), 3)

    def test_plan_is_seed_stable_and_honors_locked_excluded_and_preferred(self):
        first = self.run_plan()
        second = self.run_plan()
        self.assertEqual(first, second)
        ids = [item["voice_id"] for item in first["slots"]]
        self.assertEqual(ids[0], "af_heart")
        self.assertNotIn("af_nicole", ids + first["fallback_voice_ids"])
        self.assertEqual(len(ids), 5)
        self.assertEqual(
            [item["profile"] for item in first["slots"]],
            ["crisp", "balanced", "warm", "crisp", "balanced"],
        )

    def test_plan_changes_identity_when_manual_override_or_seed_changes(self):
        before = self.run_plan()
        self.rewrite_plan(seed=before["selection"]["seed"] + 1)
        with self.assertRaisesRegex(ValueError, "^existing child input differs$"):
            self.run_plan()

    def test_plan_rejects_invalid_manual_override_and_hard_filter_cases(self):
        cases = {
            "duplicate-locked": {"selection": {"strategy": "auto_with_manual_override", "seed": 1, "locked_voice_ids": ["af_heart", "af_heart"], "excluded_voice_ids": [], "preferred_voice_ids": []}},
            "duplicate-preferred": {"selection": {"strategy": "auto_with_manual_override", "seed": 1, "locked_voice_ids": [], "excluded_voice_ids": [], "preferred_voice_ids": ["af_bella", "af_bella"]}},
            "locked-excluded": {"selection": {"strategy": "auto_with_manual_override", "seed": 1, "locked_voice_ids": ["af_heart"], "excluded_voice_ids": ["af_heart"], "preferred_voice_ids": []}},
            "unknown": {"selection": {"strategy": "auto_with_manual_override", "seed": 1, "locked_voice_ids": ["af_unknown"], "excluded_voice_ids": [], "preferred_voice_ids": []}},
            "unsupported-duration": {"target_duration_us": 15_000_000},
            "zero-target": {"target_count": 0},
            "bool-target": {"target_count": True},
            "locked-hard-filter": {"selection": {"strategy": "auto_with_manual_override", "seed": 1, "locked_voice_ids": ["af_heart"], "excluded_voice_ids": [], "preferred_voice_ids": []}},
        }
        for name, change in cases.items():
            with self.subTest(name=name):
                self.catalog_path.write_text(json.dumps(self.catalog), encoding="utf-8")
                self.rewrite_plan(**change)
                if name == "locked-hard-filter":
                    catalog = json.loads(self.catalog_path.read_text())
                    catalog["voices"][0]["status"] = "disabled"
                    catalog["voices"][0]["disabled_reason"] = "test"
                    self.catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.run_plan()

    def test_plan_rejects_insufficient_eligible_pool_and_writes_verified_candidate_ledger(self):
        catalog = json.loads(self.catalog_path.read_text())
        catalog["voices"] = catalog["voices"][:4]
        self.catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.run_plan()
        self.catalog_path.write_text(json.dumps(self.catalog), encoding="utf-8")
        result = self.run_plan()
        candidates = json.loads((self.batch / "audio/candidate_voices.json").read_text())
        self.assertTrue(schema_matches(candidates, json.loads((ROOT / "schemas/candidate-voices.schema.json").read_text())))
        self.assertEqual(result["plan_sha256"], self.run_plan()["plan_sha256"])

    def test_plan_rejects_stale_script_and_tampered_plan_hash(self):
        result = self.run_plan()
        self.script_path.write_text('{"approved": false}', encoding="utf-8")
        with self.assertRaises(ValueError):
            self.run_plan()
        self.script_path.write_text(
            '{"version": "1.0", "approved": true, "target_duration": 30}',
            encoding="utf-8",
        )
        plan = dict(result, plan_sha256="0" * 64)
        (self.batch / "audio/multi_voice_plan.json").write_text(json.dumps(plan), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.run_plan()

    def test_plan_rejects_stale_catalog_for_existing_planned_output(self):
        self.run_plan()
        self.catalog_path.write_text(
            json.dumps(self.catalog, indent=2), encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            self.run_plan()

    def test_plan_defaults_target_and_binds_catalog_and_voice_asset_hashes(self):
        plan_path = self.batch / "audio/multi_voice_plan.json"
        raw = json.loads(plan_path.read_text())
        raw.pop("target_count")
        plan_path.write_text(json.dumps(raw), encoding="utf-8")

        result = self.run_plan()

        self.assertEqual(result["target_count"], 5)
        self.assertEqual(result["catalog_sha256"], sha256_file(self.catalog_path))
        self.assertEqual(
            result["voice_assets"],
            {
                item["voice_id"]: self.catalog["voices"][index]["asset_sha256"]
                for index, item in enumerate(self.catalog["voices"])
                if item["voice_id"] != "af_nicole"
            },
        )
        self.assertTrue(all("asset_sha256" in item for item in result["slots"]))

    def test_plan_rejects_job_path_symlinks_and_partial_planned_output(self):
        schema = json.loads((ROOT / "schemas/multi-voice-plan.schema.json").read_text())
        raw = json.loads((self.batch / "audio/multi_voice_plan.json").read_text())
        self.assertTrue(schema_matches(raw, schema))
        self.assertFalse(schema_matches(dict(raw, slots=[]), schema))

        audio = self.batch / "audio"
        outside = self.batch.parent / "outside-audio"
        outside.mkdir()
        (audio / "multi_voice_plan.json").replace(outside / "multi_voice_plan.json")
        audio.rmdir()
        audio.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.run_plan()


class _MultiVoiceChildFixture(_MultiVoiceFixture):
    def setUp(self):
        super().setUp()
        self.parent_script = self.script_path

    def assert_isolated_child_inputs(self):
        parent_before = self.parent_template.read_bytes()

        result = self.run_plan()

        for slot in result["slots"]:
            child = self.batch / slot["child_job"]
            settings = json.loads((child / "templates/audio.json").read_text())
            self.assertEqual(settings["tts"]["voice"], slot["voice_id"])
            self.assertEqual(
                settings["delivery"]["pause_profile"], slot["profile"],
            )
            self.assertEqual(
                settings["tts"]["voice_asset"],
                {"voice_id": slot["voice_id"], "sha256": slot["asset_sha256"]},
            )
            self.assertEqual(
                (child / "scripts/script.json").read_bytes(),
                self.parent_script.read_bytes(),
            )
            self.assertTrue((child / "audio").is_dir())
        self.assertEqual(self.parent_template.read_bytes(), parent_before)


class MultiVoiceChildTests(_MultiVoiceChildFixture, unittest.TestCase):
    def test_plan_creates_isolated_child_inputs_without_changing_parent_template(self):
        self.assert_isolated_child_inputs()

    def test_adaptive_children_measure_voice_duration_and_padding_independently(self):
        target_us = 36_500_000
        segments = [
            {
                "segment_id": f"seg_{index + 1:03d}", "text": f"word{index}",
                "material_category": "Hook", "target_duration": 7.3,
            }
            for index in range(5)
        ]
        self.script_path.write_text(json.dumps({
            "version": "1.0", "approved": True,
            "target_duration": target_us / 1_000_000, "segments": segments,
        }), encoding="utf-8")
        self.parent_template.write_text(json.dumps({
            "tts": {
                "command": ["python", "-m", "mlx_audio.tts.generate"],
                "model": "model", "voice": "parent_voice", "language": "en",
                "speed": 1.0,
            },
            "delivery_reference": "explainer_165", "speed_min": 0.85,
            "speed_max": 1.2,
            "delivery": {
                "slot_policy": "adaptive_total",
                "target_duration_us": target_us, "pause_profile": "balanced",
            },
            "alignment": {
                "command": [
                    sys.executable,
                    str(ROOT / "skills/tiktok-audio-builder/code/whisperx_align.py"),
                ],
                "language": "en", "min_word_confidence": 0.5,
            },
        }), encoding="utf-8")
        self.rewrite_plan(
            target_count=3, slot_profiles=["crisp", "balanced", "warm"],
            target_duration_us=target_us, script_sha256=sha256_file(self.script_path),
        )
        plan = self.run_plan()
        warm_voice = plan["slots"][2]["voice_id"]
        final_measurements = {
            "af_heart": [7_000_000] * 4 + [7_900_000],
            "af_bella": [7_000_000] * 4 + [7_300_000],
            warm_voice: [6_900_000] * 4 + [7_100_000],
        }
        runner_measurements = {
            "af_heart": {1.0: [value / 1_000_000 for value in final_measurements["af_heart"]]},
            "af_bella": {
                1.0: [8.0] * 5,
                1.1331: [value / 1_000_000 for value in final_measurements["af_bella"]],
            },
            warm_voice: {
                1.0: [8.0] * 5,
                1.1527: [value / 1_000_000 for value in final_measurements[warm_voice]],
            },
        }
        padding_by_profile = {
            "crisp": [120_000] * 5,
            "balanced": [240_000] * 5,
            "warm": [300_000, 450_000, 300_000, 450_000, 300_000],
        }
        deliveries = {}
        for slot in plan["slots"]:
            child = self.batch / slot["child_job"]
            measured_us = final_measurements[slot["voice_id"]]
            padding_us = padding_by_profile[slot["profile"]]
            starts_us, cursor_us = [], 0
            for speech_us, pause_us in zip(measured_us, padding_us):
                starts_us.append(cursor_us)
                cursor_us += speech_us + pause_us
            words = [
                {
                    "word": f"word{index}",
                    "start": (start_us + 100_000) / 1_000_000,
                    "end": (start_us + 200_000) / 1_000_000,
                    "score": 0.9,
                }
                for index, start_us in enumerate(starts_us)
            ]
            calls = []
            prepare_audio(
                child,
                runner=alignment_runner(
                    words,
                    runner=real_wav_runner(calls, runner_measurements[slot["voice_id"]]),
                ),
                binary_check=lambda _: None,
            )
            state = json.loads((child / "audio/prepared/state.json").read_text())
            deliveries[slot["voice_id"]] = state["delivery"]
            self.assertEqual(
                {command[command.index("--voice") + 1] for command in calls if "mlx_audio.tts.generate" in command},
                {slot["voice_id"]},
            )

        self.assertEqual(deliveries["af_heart"]["measured_speech_duration_us"], 35_900_000)
        self.assertEqual(deliveries["af_bella"]["measured_speech_duration_us"], 35_300_000)
        self.assertEqual(deliveries[warm_voice]["measured_speech_duration_us"], 34_700_000)
        self.assertEqual(deliveries["af_heart"]["resolved_speed"], 1.0)
        self.assertEqual(deliveries["af_bella"]["resolved_speed"], 1.1331)
        self.assertEqual(deliveries[warm_voice]["resolved_speed"], 1.1527)
        self.assertEqual(deliveries["af_heart"]["final_duration_us"], target_us)
        self.assertEqual(deliveries["af_bella"]["final_duration_us"], target_us)
        self.assertEqual(deliveries[warm_voice]["final_duration_us"], target_us)
        self.assertEqual(deliveries["af_heart"]["segment_padding_us"], [120_000] * 5)
        self.assertEqual(deliveries["af_bella"]["segment_padding_us"], [240_000] * 5)
        self.assertEqual(
            deliveries[warm_voice]["segment_padding_us"],
            [300_000, 450_000, 300_000, 450_000, 300_000],
        )

    def test_plan_reuses_matching_child_and_blocks_changed_parent_input(self):
        result = self.run_plan()
        child = self.batch / result["slots"][0]["child_job"]
        before = (child / "templates/audio.json").read_bytes()

        self.run_plan()
        self.assertEqual((child / "templates/audio.json").read_bytes(), before)
        self.parent_template.write_text(json.dumps({
            "tts": {"voice": "different_parent_voice"},
            "delivery": {"pause_profile": "balanced"},
        }), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "^existing child input differs$"):
            self.run_plan()

    def test_plan_rejects_existing_child_symlink(self):
        result = self.run_plan()
        child = self.batch / result["slots"][0]["child_job"]
        outside = self.batch.parent / "outside-child"
        child.replace(outside)
        child.symlink_to(outside, target_is_directory=True)

        with self.assertRaisesRegex(ValueError, "^path escapes job directory$"):
            self.run_plan()

    def replace_child_directory_with_symlink(self, name):
        result = self.run_plan()
        child = self.batch / result["slots"][0]["child_job"]
        source = child / name
        outside = self.batch.parent / f"outside-{name}"
        source.replace(outside)
        source.symlink_to(outside, target_is_directory=True)

    def test_plan_rejects_existing_child_scripts_directory_symlink(self):
        self.replace_child_directory_with_symlink("scripts")
        with self.assertRaisesRegex(ValueError, "^path escapes job directory$"):
            self.run_plan()

    def test_plan_rejects_existing_child_templates_directory_symlink(self):
        self.replace_child_directory_with_symlink("templates")
        with self.assertRaisesRegex(ValueError, "^path escapes job directory$"):
            self.run_plan()

    def test_plan_rejects_existing_child_audio_directory_symlink(self):
        self.replace_child_directory_with_symlink("audio")
        with self.assertRaisesRegex(ValueError, "^path escapes job directory$"):
            self.run_plan()


class MultiVoiceCliTests(_MultiVoiceChildFixture, unittest.TestCase):
    def test_cli_audio_voices_plan_routes_to_batch_planner(self):
        from tiktok_remix.__main__ import main

        output = io.StringIO()
        with (
            patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path),
            patch.object(sys, "argv", [
                "tiktok-remix", "audio", "voices", "plan", str(self.batch),
            ]),
            redirect_stdout(output),
        ):
            return_code = main()

        self.assertEqual(return_code, 0)
        self.assertEqual(
            len(json.loads(output.getvalue())["slots"]), 5,
        )

    def test_cli_audio_voices_run_and_check_route_without_changing_plan(self):
        from tiktok_remix.__main__ import main

        plan_before = (self.batch / "audio/multi_voice_plan.json").read_bytes()
        for command, function, result, expected in (
            (
                ["run", str(self.batch), "--music-library", str(self.batch)],
                "run_multi_voice", {"status": "completed"}, 0,
            ),
            (
                ["check", str(self.batch)],
                "check_multi_voice", [], 0,
            ),
        ):
            with self.subTest(command=command[0]):
                output = io.StringIO()
                with (
                    patch(f"tiktok_remix.multi_voice.{function}", return_value=result),
                    patch("tiktok_remix.multi_voice.write_multi_voice_evidence"),
                    patch.object(sys, "argv", ["tiktok-remix", "audio", "voices", *command]),
                    redirect_stdout(output),
                ):
                    self.assertEqual(main(), expected)
        self.assertEqual((self.batch / "audio/multi_voice_plan.json").read_bytes(), plan_before)

    def test_cli_completed_run_writes_gate4_evidence_and_handoff_requires_explicit_command(self):
        from tiktok_remix.__main__ import main

        with (
            patch("tiktok_remix.multi_voice.run_multi_voice", return_value={"status": "completed"}),
            patch("tiktok_remix.multi_voice.write_multi_voice_evidence") as write_evidence,
            patch.object(sys, "argv", [
                "tiktok-remix", "audio", "voices", "run", str(self.batch),
                "--music-library", str(self.batch),
            ]),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(), 0)
        write_evidence.assert_called_once_with(self.batch)

        output = io.StringIO()
        handoff = {"status": "ready", "target_count": 5}
        with (
            patch("tiktok_remix.multi_voice.build_audio_handoff", return_value=handoff) as build_handoff,
            patch.object(sys, "argv", [
                "tiktok-remix", "audio", "voices", "handoff", str(self.batch),
            ]),
            redirect_stdout(output),
        ):
            self.assertEqual(main(), 0)
        build_handoff.assert_called_once_with(self.batch)
        self.assertEqual(json.loads(output.getvalue()), handoff)


class MultiVoiceRunTests(_MultiVoiceChildFixture, unittest.TestCase):
    def _run(self, **kwargs):
        runner = kwargs.pop("runner", None)
        if "music_library" not in kwargs:
            kwargs["music_library"] = self.music_library
        with patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path):
            if runner is None:
                return run_multi_voice(self.batch, **kwargs)
            def injected_run(child, library, music):
                errors = runner(child, library)
                if not errors:
                    (child / "audio/music_candidates.json").write_text(json.dumps({
                        "tracks": [{
                            "music_id": music["track_id"],
                            "file": music["path"],
                            "sha256": music["sha256"],
                        }],
                        "rejected": {},
                    }), encoding="utf-8")
                    (child / "audio/music_plan.json").write_text(json.dumps({
                        "variants": [{
                            "music_id": music["track_id"],
                            "sha256": music["sha256"],
                        }],
                    }), encoding="utf-8")
                return errors

            with patch(
                "tiktok_remix.multi_voice._single_voice_run",
                side_effect=injected_run,
            ):
                return run_multi_voice(self.batch, **kwargs)

    def _run_with_denied_read(self, target):
        path_type = type(target)
        real_read_text = path_type.read_text

        def deny_target(path, *args, **kwargs):
            if path.resolve() == target.resolve():
                raise PermissionError(errno.EACCES, "permission denied", str(path))
            return real_read_text(path, *args, **kwargs)

        with patch.object(
            path_type, "read_text", autospec=True, side_effect=deny_target,
        ):
            return self._run(runner=lambda child, music_library: [])

    def _seed_pending_state(self):
        from tiktok_remix.multi_voice import _batch_state

        state_path = self.batch / "audio/batch_state.json"
        plan = json.loads((self.batch / "audio/multi_voice_plan.json").read_text())
        state_path.write_text(json.dumps(_batch_state(plan)), encoding="utf-8")
        self.assertEqual(json.loads(state_path.read_text())["status"], "pending")

    def test_run_public_signature_has_no_runner_injection(self):
        self.assertEqual(
            list(inspect.signature(run_multi_voice).parameters),
            ["batch_job_dir", "music_library"],
        )

    def test_first_run_without_state_accepts_only_input_only_children(self):
        self._planned_batch_with_fallbacks()

        result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "completed", result)

    def test_missing_state_with_music_selection_blocks_without_running(self):
        self._planned_batch_with_fallbacks()
        child = self.batch / "audio/voices/slot_001/attempt_001"
        (child / "audio/music_selection.json").write_text(json.dumps({
            "brief": {},
            "rankings": [{
                "music_id": "track_001", "reason": "fixed batch control", "score": 100,
            }],
        }, indent=2) + "\n", encoding="utf-8")
        calls = []

        result = self._run(runner=lambda child, music_library: calls.append(child) or [])

        self.assertEqual(result["status"], "blocked", result)
        self.assertIn("batch state", result["reason"])
        self.assertEqual(calls, [])
        self.assertFalse((self.batch / "audio/batch_state.json").exists())

    def test_missing_state_with_prepared_output_blocks_without_running(self):
        self._planned_batch_with_fallbacks()
        child = self.batch / "audio/voices/slot_001/attempt_001"
        (child / "audio/music_candidates.json").write_text(
            json.dumps({"tracks": []}), encoding="utf-8",
        )
        calls = []

        result = self._run(runner=lambda child, music_library: calls.append(child) or [])

        self.assertEqual(result["status"], "blocked", result)
        self.assertEqual(calls, [])
        self.assertFalse((self.batch / "audio/batch_state.json").exists())

    def test_missing_state_with_formal_output_blocks_without_running(self):
        self._planned_batch_with_fallbacks()
        child = self.batch / "audio/voices/slot_001/attempt_001"
        (child / "audio/voice.wav").write_bytes(b"formal audio")
        calls = []

        result = self._run(runner=lambda child, music_library: calls.append(child) or [])

        self.assertEqual(result["status"], "blocked", result)
        self.assertEqual(calls, [])
        self.assertFalse((self.batch / "audio/batch_state.json").exists())

    def test_dangling_batch_state_symlink_blocks_and_is_preserved(self):
        self._planned_batch_with_fallbacks()
        state_path = self.batch / "audio/batch_state.json"
        state_path.symlink_to(state_path.parent / "missing-state.json")
        calls = []

        result = self._run(runner=lambda child, music_library: calls.append(child) or [])

        self.assertEqual(result["status"], "blocked", result)
        self.assertEqual(calls, [])
        self.assertTrue(state_path.is_symlink())

    def test_deleted_completed_batch_state_blocks_without_rerunning(self):
        self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: [])
        state_path = self.batch / "audio/batch_state.json"
        state_path.unlink()
        calls = []

        result = self._run(runner=lambda child, music_library: calls.append(child) or [])

        self.assertEqual(result["status"], "blocked", result)
        self.assertEqual(calls, [])
        self.assertFalse(state_path.exists())

    def test_progressed_slot_status_requires_bound_music(self):
        self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: (_ for _ in ()).throw(
            RuntimeError("Metal device unavailable"),
        ))
        state_path = self.batch / "audio/batch_state.json"
        original = state_path.read_bytes()
        for status in ("running", "failed", "completed"):
            with self.subTest(status=status):
                state_path.write_bytes(original)
                state = json.loads(state_path.read_text())
                state["status"] = "running"
                state["slots"][0]["status"] = status
                state["slots"][0]["music_bound"] = False
                state["voices"][0]["status"] = status
                state_path.write_text(json.dumps(state), encoding="utf-8")
                calls = []

                result = self._run(
                    runner=lambda child, music_library: calls.append(child) or [],
                )

                self.assertEqual(result["status"], "blocked", result)
                self.assertEqual(calls, [])

    def test_state_transition_write_errors_return_environment_boundary(self):
        self._planned_batch_with_fallbacks()
        state_path = self.batch / "audio/batch_state.json"
        from tiktok_remix.multi_voice import atomic_write_json as real_atomic_write_json
        writes = 0

        def no_space_on_completed_transition(path, payload):
            nonlocal writes
            if Path(path).resolve() == state_path.resolve():
                writes += 1
                if writes == 5:
                    raise OSError(errno.ENOSPC, "No space left on device")
            return real_atomic_write_json(path, payload)

        with patch(
            "tiktok_remix.multi_voice.atomic_write_json",
            side_effect=no_space_on_completed_transition,
        ):
            result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "environment_blocked", result)
        self.assertEqual(result["queue_cursor"], 0)
        self.assertIn("No space left on device", result["reason"])

    def test_block_write_error_combines_business_and_persistence_evidence(self):
        self._planned_batch_with_fallbacks()
        state_path = self.batch / "audio/batch_state.json"
        from tiktok_remix.multi_voice import atomic_write_json as real_atomic_write_json
        writes = 0

        def deny_block_write(path, payload):
            nonlocal writes
            if Path(path).resolve() == state_path.resolve():
                writes += 1
                if writes == 5:
                    raise PermissionError(errno.EACCES, "permission denied", str(path))
            return real_atomic_write_json(path, payload)

        with patch(
            "tiktok_remix.multi_voice.atomic_write_json", side_effect=deny_block_write,
        ):
            result = self._run(runner=lambda child, music_library: ["unexpected audio defect"])

        self.assertEqual(result["status"], "environment_blocked", result)
        self.assertIn("unexpected audio defect", result["reason"])
        self.assertIn("batch state persistence failed", result["reason"])

    def test_running_slot_with_valid_formal_assets_recovers_without_rerun(self):
        self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: [])
        state_path = self.batch / "audio/batch_state.json"
        state = json.loads(state_path.read_text())
        state["status"] = "running"
        state["slots"][0]["status"] = "running"
        state["voices"][0]["status"] = "running"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        calls = []

        with patch("tiktok_remix.multi_voice.check_audio", return_value=[]):
            result = self._run(
                runner=lambda child, music_library: calls.append(child) or [],
            )

        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(calls, [])
        recovered = json.loads(state_path.read_text())
        self.assertEqual(recovered["slots"][0]["status"], "completed")

    def test_running_slot_with_tampered_formal_identity_blocks_without_rerun(self):
        self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: [])
        state_path = self.batch / "audio/batch_state.json"
        state = json.loads(state_path.read_text())
        state["status"] = "running"
        state["slots"][0]["status"] = "running"
        state["voices"][0]["status"] = "running"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        child = self.batch / "audio/voices/slot_001/attempt_001"
        (child / "audio/music_plan.json").write_text(json.dumps({
            "variants": [{"music_id": "other", "sha256": "0" * 64}],
        }), encoding="utf-8")
        calls = []

        result = self._run(runner=lambda child, music_library: calls.append(child) or [])

        self.assertEqual(result["status"], "blocked", result)
        self.assertEqual(calls, [])

    def test_real_chain_binds_fixed_selection_and_verifies_candidates_and_plan(self):
        planned = self._planned_batch_with_fallbacks()
        calls = []

        def prepared(child, music_library=None):
            calls.append(("prepare", child))
            (child / "audio/music_candidates.json").write_text(json.dumps({
                "version": "1.0", "rejected": {}, "tracks": [{
                    "music_id": "track_001",
                    "file": str(self.music_library / "tracks/track.wav"),
                    "sha256": planned["music"]["sha256"],
                }],
            }), encoding="utf-8")

        def built(child):
            calls.append(("build", child))
            selection = json.loads((child / "audio/music_selection.json").read_text())
            self.assertEqual(selection["rankings"], [{
                "music_id": "track_001", "score": 100,
                "reason": "fixed batch control",
            }])
            (child / "audio/music_plan.json").write_text(json.dumps({
                "version": "1.0", "variants": [{
                    "variant_id": "version_001", "music_id": "track_001",
                    "sha256": planned["music"]["sha256"],
                }],
            }), encoding="utf-8")

        with (
            patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path),
            patch("tiktok_remix.multi_voice.prepare_audio", side_effect=prepared),
            patch("tiktok_remix.multi_voice.build_audio", side_effect=built),
            patch("tiktok_remix.multi_voice.check_audio", return_value=[]),
        ):
            result = run_multi_voice(self.batch, self.music_library)

        self.assertEqual(result["status"], "completed")
        self.assertEqual([name for name, _ in calls], ["prepare", "build"] * 5)
        for slot in result["successful_slots"]:
            child = self.batch / slot["child_job"]
            manifest = json.loads((child / "audio/input_manifest.json").read_text())
            self.assertNotIn("music_selection_sha256", manifest)

    def test_real_chain_blocks_wrong_fixed_music_plan(self):
        planned = self._planned_batch_with_fallbacks()

        def prepared(child, music_library=None):
            (child / "audio/music_candidates.json").write_text(json.dumps({
                "tracks": [{
                    "music_id": "track_001",
                    "file": str(self.music_library / "tracks/track.wav"),
                    "sha256": planned["music"]["sha256"],
                }], "rejected": {},
            }), encoding="utf-8")

        def built(child):
            (child / "audio/music_plan.json").write_text(json.dumps({
                "variants": [{"music_id": "other", "sha256": "0" * 64}],
            }), encoding="utf-8")

        with (
            patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path),
            patch("tiktok_remix.multi_voice.prepare_audio", side_effect=prepared),
            patch("tiktok_remix.multi_voice.build_audio", side_effect=built),
            patch("tiktok_remix.multi_voice.check_audio", return_value=[]),
        ):
            result = run_multi_voice(self.batch, self.music_library)

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["queue_cursor"], 0)

    def test_real_chain_blocks_empty_fixed_music_plan(self):
        planned = self._planned_batch_with_fallbacks()

        def prepared(child, music_library=None):
            (child / "audio/music_candidates.json").write_text(json.dumps({
                "tracks": [{
                    "music_id": "track_001",
                    "file": str(self.music_library / "tracks/track.wav"),
                    "sha256": planned["music"]["sha256"],
                }], "rejected": {},
            }), encoding="utf-8")

        def built(child):
            (child / "audio/music_plan.json").write_text(
                json.dumps({"variants": []}), encoding="utf-8",
            )

        with (
            patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path),
            patch("tiktok_remix.multi_voice.prepare_audio", side_effect=prepared),
            patch("tiktok_remix.multi_voice.build_audio", side_effect=built),
            patch("tiktok_remix.multi_voice.check_audio", return_value=[]),
        ):
            result = run_multi_voice(self.batch, self.music_library)

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["queue_cursor"], 0)

    def test_real_chain_blocks_candidate_hash_lie(self):
        self._planned_batch_with_fallbacks()

        def prepared(child, music_library=None):
            (child / "audio/music_candidates.json").write_text(json.dumps({
                "tracks": [{
                    "music_id": "track_001",
                    "file": str(self.music_library / "tracks/track.wav"),
                    "sha256": "0" * 64,
                }], "rejected": {},
            }), encoding="utf-8")

        with (
            patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path),
            patch("tiktok_remix.multi_voice.prepare_audio", side_effect=prepared),
            patch("tiktok_remix.multi_voice.build_audio"),
            patch("tiktok_remix.multi_voice.check_audio", return_value=[]),
        ):
            result = run_multi_voice(self.batch, self.music_library)

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["queue_cursor"], 0)

    def test_run_blocks_catalog_asset_eligibility_drift(self):
        planned = self._planned_batch_with_fallbacks()
        voice_id = planned["slots"][0]["voice_id"]
        (self.batch / "voices" / f"{voice_id}.safetensors").write_bytes(b"changed")
        calls = []

        result = self._run(runner=lambda child, music_library: calls.append(child) or [])

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["queue_cursor"], 0)
        self.assertEqual(calls, [])

    def test_technical_audio_failures_consume_fallbacks(self):
        self._planned_batch_with_fallbacks()
        failures = iter((
            RuntimeError("TTS produced no WAV for seg_001"),
            ValueError("invalid WhisperX output"),
        ))

        result = self._run(runner=lambda child, music_library: (_ for _ in ()).throw(next(failures)))

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["queue_cursor"], 2)
        self.assertEqual(len(result["failed_attempts"]), 2)

    def test_environment_os_and_missing_executable_do_not_consume_fallback(self):
        self._planned_batch_with_fallbacks()

        blocked = self._run(runner=lambda child, music_library: (_ for _ in ()).throw(
            OSError(errno.ENOSPC, "No space left on device"),
        ))

        self.assertEqual(blocked["status"], "environment_blocked")
        self.assertEqual(blocked["queue_cursor"], 0)

    def test_command_permission_error_does_not_consume_fallback(self):
        self._planned_batch_with_fallbacks()

        blocked = self._run(runner=lambda child, music_library: (_ for _ in ()).throw(
            subprocess.CalledProcessError(
                1, ["ffmpeg"], stderr="Permission denied",
            ),
        ))

        self.assertEqual(blocked["status"], "environment_blocked")
        self.assertEqual(blocked["queue_cursor"], 0)

    def test_command_disk_full_error_does_not_consume_fallback(self):
        self._planned_batch_with_fallbacks()

        blocked = self._run(runner=lambda child, music_library: (_ for _ in ()).throw(
            subprocess.CalledProcessError(
                1, ["ffmpeg"], output="No space left on device",
            ),
        ))

        self.assertEqual(blocked["status"], "environment_blocked")
        self.assertEqual(blocked["queue_cursor"], 0)

    def test_missing_tts_executable_does_not_consume_fallback(self):
        self._planned_batch_with_fallbacks()

        blocked = self._run(runner=lambda child, music_library: (_ for _ in ()).throw(
            FileNotFoundError(errno.ENOENT, "No such file or directory", "mlx_audio"),
        ))

        self.assertEqual(blocked["status"], "environment_blocked")
        self.assertEqual(blocked["queue_cursor"], 0)

    def test_command_speed_and_loudness_failures_are_technical(self):
        self._planned_batch_with_fallbacks()
        failures = iter((
            subprocess.CalledProcessError(1, ["ffmpeg", "-i", "generated.wav"]),
            ValueError("configured speed bounds are invalid"),
            ValueError("invalid loudnorm output"),
        ))

        result = self._run(runner=lambda child, music_library: (_ for _ in ()).throw(next(failures)))

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["queue_cursor"], 2)
        self.assertEqual(len(result["failed_attempts"]), 3)

    def test_runtime_identity_marker_beats_environment_marker(self):
        self._planned_batch_with_fallbacks()

        result = self._run(runner=lambda child, music_library: (_ for _ in ()).throw(
            RuntimeError("prepared narration fingerprint mismatch on Metal"),
        ))

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["queue_cursor"], 0)

    def test_check_identity_has_priority_over_environment_marker(self):
        self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: [])

        with patch(
            "tiktok_remix.multi_voice.check_audio",
            return_value=["formal audio hash mismatch; Metal device unavailable"],
        ):
            result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["queue_cursor"], 0)

    def test_unicode_music_manifest_blocks_and_persists_state(self):
        self._planned_batch_with_fallbacks()
        (self.music_library / "music.json").write_bytes(b"\xff")

        result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(
            json.loads((self.batch / "audio/batch_state.json").read_text())["status"],
            "blocked",
        )

    def test_plan_permission_error_is_environment_blocked(self):
        self._planned_batch_with_fallbacks()

        result = self._run_with_denied_read(
            self.batch / "audio/multi_voice_plan.json",
        )

        self.assertEqual(result["status"], "environment_blocked", result)
        self.assertFalse((self.batch / "audio/batch_state.json").exists())

    def test_template_permission_error_before_initial_state_is_not_persisted(self):
        self._planned_batch_with_fallbacks()

        result = self._run_with_denied_read(self.parent_template)

        self.assertEqual(result["status"], "environment_blocked", result)
        self.assertFalse((self.batch / "audio/batch_state.json").exists())

    def test_state_permission_error_is_environment_blocked_without_rewrite(self):
        self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: (_ for _ in ()).throw(
            RuntimeError("Metal device unavailable"),
        ))
        state_path = self.batch / "audio/batch_state.json"
        before = state_path.read_bytes()

        result = self._run_with_denied_read(state_path)

        self.assertEqual(result["status"], "environment_blocked", result)
        self.assertEqual(state_path.read_bytes(), before)

    def test_initial_state_write_permission_error_returns_evidence_boundary(self):
        self._planned_batch_with_fallbacks()
        state_path = self.batch / "audio/batch_state.json"
        from tiktok_remix.multi_voice import atomic_write_json as real_atomic_write_json

        def deny_state_write(path, payload):
            if Path(path).resolve() == state_path.resolve():
                raise PermissionError(errno.EACCES, "permission denied", str(path))
            return real_atomic_write_json(path, payload)

        with patch(
            "tiktok_remix.multi_voice.atomic_write_json",
            side_effect=deny_state_write,
        ):
            result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "environment_blocked", result)
        self.assertIn("permission denied", result["reason"])
        self.assertFalse(state_path.exists())

    def test_invalid_plan_template_and_state_json_remain_blocked(self):
        self._planned_batch_with_fallbacks()
        plan_path = self.batch / "audio/multi_voice_plan.json"
        plan_before = plan_path.read_bytes()
        plan_path.write_text("{", encoding="utf-8")
        self.assertEqual(
            self._run(runner=lambda child, music_library: [])["status"], "blocked",
        )
        plan_path.write_bytes(plan_before)

        template_before = self.parent_template.read_bytes()
        self.parent_template.write_text("{", encoding="utf-8")
        self.assertEqual(
            self._run(runner=lambda child, music_library: [])["status"], "blocked",
        )
        self.parent_template.write_bytes(template_before)

        state_path = self.batch / "audio/batch_state.json"
        state_path.write_text("{", encoding="utf-8")
        self.assertEqual(
            self._run(runner=lambda child, music_library: [])["status"], "blocked",
        )

    def test_tampered_fixed_selection_blocks_resume(self):
        self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: (_ for _ in ()).throw(
            RuntimeError("Metal device unavailable"),
        ))
        selection = self.batch / "audio/voices/slot_001/attempt_001/audio/music_selection.json"
        selection.write_text('{"brief": {}, "rankings": []}', encoding="utf-8")

        result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["queue_cursor"], 0)

    def test_completed_resume_rechecks_plan_after_check(self):
        self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: [])
        child = self.batch / "audio/voices/slot_001/attempt_001"
        plan_path = child / "audio/music_plan.json"

        def mutate_during_check(_child):
            plan_path.write_text(json.dumps({
                "variants": [{"music_id": "other", "sha256": "0" * 64}],
            }), encoding="utf-8")
            return []

        with patch("tiktok_remix.multi_voice.check_audio", side_effect=mutate_during_check):
            after = self._run(runner=lambda child, music_library: [])
        self.assertEqual(after["status"], "blocked")

    def test_completed_resume_rechecks_candidates_before_check(self):
        self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: [])
        child = self.batch / "audio/voices/slot_001/attempt_001"
        candidates = child / "audio/music_candidates.json"
        candidates.write_text(json.dumps({"tracks": []}), encoding="utf-8")
        calls = []
        with patch("tiktok_remix.multi_voice.check_audio", side_effect=lambda child: calls.append(child) or []):
            before = self._run(runner=lambda child, music_library: [])
        self.assertEqual(before["status"], "blocked")
        self.assertEqual(calls, [])

    def test_completed_candidate_permission_error_is_environment_blocked(self):
        self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: [])
        child = self.batch / "audio/voices/slot_001/attempt_001"
        target = child / "audio/music_candidates.json"
        path_type = type(target)
        real_read_text = path_type.read_text

        def deny_candidate(path, *args, **kwargs):
            if path.name == target.name:
                raise PermissionError(errno.EACCES, "permission denied", str(path))
            return real_read_text(path, *args, **kwargs)

        with (
            patch.object(path_type, "read_text", autospec=True, side_effect=deny_candidate),
            patch("tiktok_remix.multi_voice.check_audio", return_value=[]),
        ):
            result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "environment_blocked", result)
        self.assertEqual(result["queue_cursor"], 0)

    def test_completed_music_plan_permission_error_is_environment_blocked(self):
        self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: [])
        child = self.batch / "audio/voices/slot_001/attempt_001"
        target = child / "audio/music_plan.json"
        path_type = type(target)
        real_read_text = path_type.read_text

        def deny_plan(path, *args, **kwargs):
            if path.name == target.name:
                raise PermissionError(errno.EACCES, "permission denied", str(path))
            return real_read_text(path, *args, **kwargs)

        with (
            patch.object(path_type, "read_text", autospec=True, side_effect=deny_plan),
            patch("tiktok_remix.multi_voice.check_audio", return_value=[]),
        ):
            result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "environment_blocked", result)
        self.assertEqual(result["queue_cursor"], 0)

    def test_existing_fixed_music_selection_is_adopted_without_rewrite(self):
        self._planned_batch_with_fallbacks()
        self._seed_pending_state()
        child = self.batch / "audio/voices/slot_001/attempt_001"
        selection_path = child / "audio/music_selection.json"
        selection = {
            "brief": {},
            "rankings": [{
                "music_id": "track_001", "reason": "fixed batch control", "score": 100,
            }],
        }
        before = (json.dumps(selection, indent=2) + "\n").encode()
        selection_path.write_bytes(before)
        manifest_path = child / "audio/input_manifest.json"
        manifest_before = manifest_path.read_bytes()
        from tiktok_remix.multi_voice import atomic_write_json as real_atomic_write_json

        def reject_selection_rewrite(path, payload):
            if Path(path).resolve() == selection_path.resolve():
                raise AssertionError("verified fixed music selection was rewritten")
            return real_atomic_write_json(path, payload)

        with patch(
            "tiktok_remix.multi_voice.atomic_write_json",
            side_effect=reject_selection_rewrite,
        ):
            result = self._run(runner=lambda child, music_library: [])

        state = json.loads((self.batch / "audio/batch_state.json").read_text())
        self.assertEqual(result["status"], "completed", result)
        self.assertTrue(state["slots"][0]["music_bound"])
        self.assertEqual(selection_path.read_bytes(), before)
        self.assertEqual(manifest_path.read_bytes(), manifest_before)

    def test_missing_fixed_music_selection_write_failure_keeps_binding_false(self):
        self._planned_batch_with_fallbacks()
        selection_path = (
            self.batch
            / "audio/voices/slot_001/attempt_001/audio/music_selection.json"
        )
        from tiktok_remix.multi_voice import atomic_write_json as real_atomic_write_json

        def no_space_for_selection(path, payload):
            if Path(path).resolve() == selection_path.resolve():
                raise OSError(errno.ENOSPC, "No space left on device")
            return real_atomic_write_json(path, payload)

        with patch(
            "tiktok_remix.multi_voice.atomic_write_json",
            side_effect=no_space_for_selection,
        ):
            result = self._run(runner=lambda child, music_library: [])

        state = json.loads((self.batch / "audio/batch_state.json").read_text())
        self.assertEqual(result["status"], "environment_blocked", result)
        self.assertFalse(state["slots"][0]["music_bound"])
        self.assertFalse(selection_path.exists())

    def test_dangling_fixed_music_selection_symlink_is_not_replaced(self):
        self._planned_batch_with_fallbacks()
        selection_path = (
            self.batch
            / "audio/voices/slot_001/attempt_001/audio/music_selection.json"
        )
        selection_path.symlink_to(selection_path.parent / "missing-selection.json")

        result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "blocked", result)
        self.assertTrue(selection_path.is_symlink())

    def test_failed_bound_candidate_missing_selection_blocks_before_fallback(self):
        planned = self._planned_batch_with_fallbacks()

        def fail_primary(child, music_library):
            voice_id = json.loads((child / "audio/input_manifest.json").read_text())["voice_id"]
            return ["candidate technical failure"] if voice_id == "af_nicole" else []

        original_mkdtemp = tempfile.mkdtemp

        def no_space_for_attempt(*args, **kwargs):
            if str(kwargs.get("prefix", "")).startswith(".attempt_002-"):
                raise OSError(errno.ENOSPC, "No space left on device")
            return original_mkdtemp(*args, **kwargs)

        with patch("tiktok_remix.multi_voice.tempfile.mkdtemp", side_effect=no_space_for_attempt):
            blocked = self._run(runner=fail_primary)
        self.assertEqual(blocked["status"], "environment_blocked")

        state_path = self.batch / "audio/batch_state.json"
        state = json.loads(state_path.read_text())
        self.assertTrue(state["slots"][3]["music_bound"])
        failed_child = self.batch / "audio/voices/slot_004/attempt_001"
        failed_selection = failed_child / "audio/music_selection.json"
        failed_selection.unlink()
        calls = []

        resumed = self._run(
            runner=lambda child, music_library: calls.append(child) or [],
        )

        self.assertEqual(resumed["status"], "blocked", resumed)
        self.assertEqual(resumed["queue_cursor"], 0)
        self.assertEqual(calls, [])

    def test_fallback_creation_environment_failure_does_not_consume_fallback(self):
        self._planned_batch_with_fallbacks()

        def fail_fallback(child, music_library):
            voice_id = json.loads((child / "audio/input_manifest.json").read_text())["voice_id"]
            return ["candidate technical failure"] if voice_id == "af_nicole" else []

        original_mkdtemp = tempfile.mkdtemp

        def no_space_for_attempt(*args, **kwargs):
            if str(kwargs.get("prefix", "")).startswith(".attempt_002-"):
                raise OSError(errno.ENOSPC, "No space left on device")
            return original_mkdtemp(*args, **kwargs)

        with patch("tiktok_remix.multi_voice.tempfile.mkdtemp", side_effect=no_space_for_attempt):
            result = self._run(runner=fail_fallback)

        state = json.loads((self.batch / "audio/batch_state.json").read_text())
        self.assertEqual(result["status"], "environment_blocked")
        self.assertEqual(state["queue_cursor"], 0)
        self.assertEqual(state["slots"][3]["status"], "failed")
        self.assertEqual(state["voices"][3]["status"], "failed")

    def test_fallback_mapping_write_failure_reports_last_durable_cursor(self):
        self._planned_batch_with_fallbacks()
        state_path = self.batch / "audio/batch_state.json"
        from tiktok_remix.multi_voice import atomic_write_json as real_atomic_write_json

        def reject_fallback_mapping(path, payload):
            if (
                Path(path).resolve() == state_path.resolve()
                and payload.get("queue_cursor") == 1
            ):
                raise OSError(errno.ENOSPC, "No space left on device")
            return real_atomic_write_json(path, payload)

        with patch(
            "tiktok_remix.multi_voice.atomic_write_json",
            side_effect=reject_fallback_mapping,
        ):
            result = self._run(runner=lambda child, music_library: (
                ["candidate technical failure"]
                if json.loads((child / "audio/input_manifest.json").read_text())["voice_id"] == "af_nicole"
                else []
            ))

        durable = json.loads(state_path.read_text())
        self.assertEqual(result["status"], "environment_blocked", result)
        self.assertEqual(result["queue_cursor"], 0)
        self.assertEqual(durable["queue_cursor"], 0)
        self.assertEqual(result["fallback_voice_ids"], ["af_sky", "af_zoe"])

    def _add_voice(self, voice_id):
        asset = self.batch / "voices" / f"{voice_id}.safetensors"
        asset.write_bytes(voice_id.encode() * 100)
        self.catalog["voices"].append({
            "voice_id": voice_id, "filename": f"voices/{voice_id}.safetensors",
            "asset_sha256": sha256_file(asset), "size_bytes": asset.stat().st_size,
            "language": "a", "status": "enabled", "upstream_labels": ["A"],
            "evidence_refs": ["VOICES.md#test"],
        })
        self.catalog_path.write_text(json.dumps(self.catalog), encoding="utf-8")

    def _planned_batch_with_fallbacks(
        self, *, target_count=5, target_duration_us=30_000_000,
    ):
        self._add_voice("af_zoe")
        self.music_library = self.batch.parent / "music-library"
        (self.music_library / "tracks").mkdir(parents=True)
        track = self.music_library / "tracks/track.wav"
        track.write_bytes(b"verified fixed music")
        (self.music_library / "music.json").write_text(json.dumps({
            "version": "1.0", "tracks": [{
                "music_id": "track_001", "file": "tracks/track.wav",
                "sha256": "0" * 64,
            }],
        }), encoding="utf-8")
        raw = json.loads((self.batch / "audio/multi_voice_plan.json").read_text())
        if target_duration_us != 30_000_000:
            script = json.loads(self.script_path.read_text())
            script["target_duration"] = target_duration_us / 1_000_000
            self.script_path.write_text(json.dumps(script), encoding="utf-8")
        effective_target_count = 5 if target_count is None else target_count
        if target_count is None:
            raw.pop("target_count")
        else:
            raw["target_count"] = target_count
        raw["target_duration_us"] = target_duration_us
        raw["script_sha256"] = sha256_file(self.script_path)
        raw["slot_profiles"] = (
            ["crisp", "balanced", "warm"] * ((effective_target_count + 2) // 3)
        )[:effective_target_count]
        raw["selection"] = {
            "strategy": "auto_with_manual_override", "seed": 1,
            "locked_voice_ids": [
                "af_heart", "af_bella", "af_kore", "af_nicole", "af_sarah",
            ][:effective_target_count],
            "excluded_voice_ids": [], "preferred_voice_ids": [],
        }
        raw["music"]["sha256"] = sha256_file(track)
        (self.batch / "audio/multi_voice_plan.json").write_text(json.dumps(raw), encoding="utf-8")
        return self.run_plan()

    def _rehash_plan(self):
        path = self.batch / "audio/multi_voice_plan.json"
        raw = json.loads(path.read_text())
        raw.pop("plan_sha256")
        raw["plan_sha256"] = hashlib.sha256(
            json.dumps(raw, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest()
        path.write_text(json.dumps(raw), encoding="utf-8")

    def _start_blocked_batch(self):
        planned = self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: (_ for _ in ()).throw(
            RuntimeError("Metal device unavailable"),
        ))
        return planned

    def test_run_replaces_only_technical_failure_and_stops_at_target_count(self):
        planned = self._planned_batch_with_fallbacks(
            target_duration_us=36_500_000,
        )

        def fake_single_voice_runner(child, music_library):
            manifest = json.loads((child / "audio/input_manifest.json").read_text())
            voice_id = manifest["voice_id"]
            slot = next(item for item in planned["slots"] if item["slot_id"] == child.parent.name)
            self.assertEqual(
                json.loads((child / "scripts/script.json").read_text())["target_duration"],
                36.5,
            )
            self.assertEqual(
                json.loads((child / "templates/audio.json").read_text())["delivery"]["pause_profile"],
                slot["profile"],
            )
            return ["candidate technical failure"] if voice_id == "af_nicole" else []

        result = self._run(runner=fake_single_voice_runner)

        self.assertEqual(len(result["successful_slots"]), 5)
        self.assertEqual(planned["target_count"], 5)
        self.assertTrue(all(
            json.loads((self.batch / slot["child_job"] / "scripts/script.json").read_text())["target_duration"] == 36.5
            for slot in result["successful_slots"]
        ))
        self.assertEqual(result["failed_attempts"][0]["voice_id"], "af_nicole")
        self.assertEqual(result["successful_slots"][2]["profile"], "warm")
        self.assertTrue((self.batch / "audio/voices/slot_004/attempt_002").exists())
        self.assertFalse((self.batch / "audio/voices/slot_005/attempt_002").exists())

    def test_dynamic_36_5s_omitted_target_count_defaults_to_five(self):
        planned = self._planned_batch_with_fallbacks(
            target_count=None, target_duration_us=36_500_000,
        )
        calls = []

        result = self._run(runner=lambda child, _music_library: calls.append(child) or [])

        self.assertEqual(planned["target_count"], 5)
        self.assertEqual(len(planned["slots"]), 5)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(len(result["successful_slots"]), 5)
        self.assertEqual(len(calls), 5)

    def test_dynamic_36_5s_explicit_target_replaces_one_voice_then_stops(self):
        planned = self._planned_batch_with_fallbacks(
            target_count=3, target_duration_us=36_500_000,
        )
        calls = []

        def fail_one_candidate(child, _music_library):
            voice_id = json.loads((child / "audio/input_manifest.json").read_text())["voice_id"]
            calls.append(voice_id)
            return ["candidate technical failure"] if voice_id == planned["slots"][1]["voice_id"] else []

        result = self._run(runner=fail_one_candidate)

        self.assertEqual(planned["target_count"], 3)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(len(result["successful_slots"]), 3)
        self.assertEqual(result["queue_cursor"], 1)
        self.assertEqual(len(calls), 4)
        self.assertTrue((self.batch / "audio/voices/slot_002/attempt_002").exists())
        self.assertFalse((self.batch / "audio/voices/slot_003/attempt_002").exists())

    def test_dynamic_36_5s_explicit_target_aggregates_density_failure_without_gate4(self):
        planned = self._planned_batch_with_fallbacks(
            target_count=3, target_duration_us=36_500_000,
        )
        failure = {
            "failure_code": "script_density_too_low",
            "measured_speech_us": 22_525_000,
            "speech_budget_us": 35_300_000,
            "required_speed": 0.6381,
            "speed_min": 0.85,
            "speed_max": 1.2,
            "target_duration_us": 36_500_000,
            "suggested_action": "reopen_gate_02",
        }

        def fail_all_candidates(child, _music_library):
            error = ValueError("adaptive speed correction is outside configured bounds")
            error.failure = failure
            raise error

        result = self._run(runner=fail_all_candidates)

        self.assertEqual(planned["target_count"], 3)
        self.assertEqual(result["status"], "blocked", result)
        self.assertEqual(result["queue_cursor"], len(planned["fallback_voice_ids"]))
        self.assertEqual(len(result["successful_slots"]), 0)
        self.assertEqual(
            len(result["failed_attempts"]), len(planned["fallback_voice_ids"]) + 1,
        )
        self.assertEqual(result["suggested_actions"], ["reopen_gate_02"])
        self.assertTrue(all(
            item["failure"] == failure for item in result["failed_attempts"]
        ))
        self.assertFalse((self.batch / "audio/technical_matrix.json").exists())
        self.assertFalse((self.batch / "reviews/gate_04/index.html").exists())

    def test_run_persists_density_failure_on_failed_voice_only(self):
        self._planned_batch_with_fallbacks()
        failure = {
            "failure_code": "script_density_too_low",
            "measured_speech_us": 22_525_000,
            "speech_budget_us": 29_280_000,
            "required_speed": 0.7693,
            "speed_min": 0.85,
            "speed_max": 1.2,
            "target_duration_us": 30_480_000,
            "suggested_action": "reopen_gate_02",
        }

        def fail_density(child, music_library):
            voice_id = json.loads((child / "audio/input_manifest.json").read_text())["voice_id"]
            if voice_id == "af_nicole":
                error = ValueError("adaptive speed correction is outside configured bounds")
                error.failure = failure
                raise error
            return []

        result = self._run(runner=fail_density)
        state = json.loads((self.batch / "audio/batch_state.json").read_text())
        failed = next(voice for voice in state["voices"] if voice["voice_id"] == "af_nicole")

        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(failed["failure"], failure)
        self.assertNotIn("failure", state["slots"][3])
        self.assertTrue(schema_matches(
            state,
            json.loads((ROOT / "schemas/batch-state.schema.json").read_text()),
        ))

        with patch("tiktok_remix.multi_voice.check_audio", return_value=[]):
            recovered = self._run(runner=lambda child, music_library: [])
        restored = json.loads((self.batch / "audio/batch_state.json").read_text())
        restored_failure = next(
            voice for voice in restored["voices"] if voice["voice_id"] == "af_nicole"
        )
        self.assertEqual(recovered["status"], "completed", recovered)
        self.assertEqual(restored_failure["failure"], failure)

    def test_environment_failure_does_not_persist_density_payload(self):
        self._planned_batch_with_fallbacks()

        blocked = self._run(runner=lambda child, music_library: (_ for _ in ()).throw(
            OSError(errno.ENOSPC, "No space left on device"),
        ))
        state = json.loads((self.batch / "audio/batch_state.json").read_text())

        self.assertEqual(blocked["status"], "environment_blocked")
        self.assertEqual(blocked["queue_cursor"], 0)
        self.assertNotIn("failure", state["voices"][0])

    def test_environment_block_does_not_consume_fallback(self):
        planned = self._planned_batch_with_fallbacks(
            target_count=3, target_duration_us=36_500_000,
        )
        original_fallbacks = planned["fallback_voice_ids"]

        def metal_blocked_runner(child, music_library):
            raise RuntimeError("Metal device unavailable")

        blocked = self._run(runner=metal_blocked_runner)

        self.assertEqual(blocked["status"], "environment_blocked")
        self.assertEqual(blocked["queue_cursor"], 0)
        self.assertEqual(blocked["fallback_voice_ids"], original_fallbacks)

    def test_resume_reuses_checked_child_and_continues_next_candidate(self):
        planned = self._planned_batch_with_fallbacks()
        calls = []

        def block_after_first(child, music_library):
            voice_id = json.loads((child / "audio/input_manifest.json").read_text())["voice_id"]
            calls.append(voice_id)
            if voice_id == planned["slots"][1]["voice_id"]:
                raise RuntimeError("Metal device unavailable")
            return []

        self._run(runner=block_after_first)
        calls.clear()
        with patch("tiktok_remix.multi_voice.check_audio", return_value=[]):
            result = self._run(
                runner=lambda child, music_library: calls.append(
                    json.loads((child / "audio/input_manifest.json").read_text())["voice_id"]
                ) or [],
            )

        self.assertEqual(result["status"], "completed")
        self.assertNotIn(planned["slots"][0]["voice_id"], calls)
        self.assertEqual(len(result["successful_slots"]), 5)

    def test_resume_blocks_invalid_completed_child_without_consuming_fallback(self):
        self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: [])

        def checked(child):
            voice_id = json.loads((child / "audio/input_manifest.json").read_text())["voice_id"]
            return ["timings script hash mismatch"] if voice_id == "af_nicole" else []

        with patch("tiktok_remix.multi_voice.check_audio", side_effect=checked):
            result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["fallback_voice_ids"], ["af_sky", "af_zoe"])
        self.assertFalse((self.batch / "audio/voices/slot_004/attempt_002").exists())

    def test_resume_classifies_completed_check_exceptions_and_persists_block(self):
        self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: [])

        with patch("tiktok_remix.multi_voice.check_audio", side_effect=RuntimeError("Metal device unavailable")):
            environment = self._run(runner=lambda child, music_library: [])
        self.assertEqual(environment["status"], "environment_blocked")
        self.assertEqual(json.loads((self.batch / "audio/batch_state.json").read_text())["status"], "blocked")

        with patch("tiktok_remix.multi_voice.check_audio", side_effect=ValueError("unexpected checked asset")):
            unknown = self._run(runner=lambda child, music_library: [])
        self.assertEqual(unknown["status"], "blocked")
        self.assertEqual(json.loads((self.batch / "audio/batch_state.json").read_text())["status"], "blocked")

    def test_resume_classifies_completed_environment_check_result(self):
        self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: [])

        with patch("tiktok_remix.multi_voice.check_audio", return_value=["Metal device unavailable"]):
            result = self._run(runner=lambda child, music_library: [])

        state = json.loads((self.batch / "audio/batch_state.json").read_text())
        self.assertEqual(result["status"], "environment_blocked")
        self.assertEqual(state["slots"][0]["status"], "completed")
        self.assertEqual(state["queue_cursor"], 0)

    def test_fallback_mapping_is_persisted_before_run_and_resumed_exactly(self):
        planned = self._planned_batch_with_fallbacks()
        snapshots = []

        def block_fallback(child, music_library):
            voice_id = json.loads((child / "audio/input_manifest.json").read_text())["voice_id"]
            if voice_id == "af_nicole":
                return ["candidate technical failure"]
            if voice_id == planned["fallback_voice_ids"][0]:
                snapshots.append(json.loads((self.batch / "audio/batch_state.json").read_text()))
                raise RuntimeError("Metal device unavailable")
            return []

        blocked = self._run(runner=block_fallback)
        mapped = snapshots[0]["slots"][3]
        self.assertEqual(blocked["status"], "environment_blocked")
        self.assertEqual(snapshots[0]["queue_cursor"], 1)
        self.assertEqual(mapped["voice_id"], planned["fallback_voice_ids"][0])
        self.assertEqual(mapped["attempt_id"], "attempt_002")
        self.assertEqual(mapped["child_job"], "audio/voices/slot_004/attempt_002")

        fallback = self.batch / mapped["child_job"]
        (fallback / "scripts/script.json").write_text('{"tampered": true}', encoding="utf-8")
        calls = []
        resumed = self._run(runner=lambda child, music_library: calls.append(child) or [])
        self.assertEqual(resumed["status"], "blocked")
        self.assertEqual(calls, [])

    def test_input_identity_change_blocks_batch_without_consuming_fallback(self):
        planned = self._start_blocked_batch()
        self.parent_template.write_text(json.dumps({
            "tts": {"voice": "changed"}, "delivery": {"pause_profile": "balanced"},
        }), encoding="utf-8")

        result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["fallback_voice_ids"], planned["fallback_voice_ids"])

    def test_script_identity_change_blocks_batch_without_consuming_fallback(self):
        planned = self._start_blocked_batch()
        self.script_path.write_text('{"version": "1.0", "approved": true, "changed": true}', encoding="utf-8")
        raw = json.loads((self.batch / "audio/multi_voice_plan.json").read_text())
        raw["script_sha256"] = sha256_file(self.script_path)
        (self.batch / "audio/multi_voice_plan.json").write_text(json.dumps(raw), encoding="utf-8")
        self._rehash_plan()

        result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["fallback_voice_ids"], planned["fallback_voice_ids"])

    def test_catalog_identity_change_blocks_batch_without_consuming_fallback(self):
        planned = self._start_blocked_batch()
        self.catalog_path.write_text(json.dumps(self.catalog, indent=2), encoding="utf-8")
        raw = json.loads((self.batch / "audio/multi_voice_plan.json").read_text())
        raw["catalog_sha256"] = sha256_file(self.catalog_path)
        (self.batch / "audio/multi_voice_plan.json").write_text(json.dumps(raw), encoding="utf-8")
        self._rehash_plan()

        result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["fallback_voice_ids"], planned["fallback_voice_ids"])

    def test_plan_identity_change_blocks_batch_without_consuming_fallback(self):
        planned = self._start_blocked_batch()
        raw = json.loads((self.batch / "audio/multi_voice_plan.json").read_text())
        raw["selection"]["seed"] += 1
        (self.batch / "audio/multi_voice_plan.json").write_text(json.dumps(raw), encoding="utf-8")
        self._rehash_plan()

        result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["fallback_voice_ids"], planned["fallback_voice_ids"])

    def test_bgm_identity_change_blocks_batch_without_consuming_fallback(self):
        planned = self._planned_batch_with_fallbacks()
        (self.music_library / "tracks/track.wav").write_bytes(b"changed music")

        result = self._run(runner=lambda child, music_library: [])

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["fallback_voice_ids"], planned["fallback_voice_ids"])

    def test_run_blocks_missing_or_ambiguous_music_library(self):
        planned = self._planned_batch_with_fallbacks()
        missing = self._run(music_library=None, runner=lambda child, music_library: [])
        self.assertEqual(missing["status"], "blocked")
        self.assertEqual(missing["fallback_voice_ids"], planned["fallback_voice_ids"])

        manifest = json.loads((self.music_library / "music.json").read_text())
        manifest["tracks"].append(dict(manifest["tracks"][0]))
        (self.music_library / "music.json").write_text(json.dumps(manifest), encoding="utf-8")
        ambiguous = self._run(runner=lambda child, music_library: [])
        self.assertEqual(ambiguous["status"], "blocked")

    def test_run_blocks_unsafe_music_library_paths(self):
        self._planned_batch_with_fallbacks()
        outside = self.batch.parent / "outside.wav"
        outside.write_bytes(b"verified fixed music")

        linked_library = self.batch.parent / "linked-library"
        linked_library.symlink_to(self.music_library, target_is_directory=True)

        linked_manifest = self.batch.parent / "linked-manifest"
        linked_manifest.mkdir()
        (linked_manifest / "music.json").symlink_to(self.music_library / "music.json")

        escaped = self.batch.parent / "escaped-library"
        escaped.mkdir()
        (escaped / "music.json").write_text(json.dumps({
            "tracks": [{"music_id": "track_001", "file": "../outside.wav"}],
        }), encoding="utf-8")

        linked_track = self.batch.parent / "linked-track-library"
        (linked_track / "tracks").mkdir(parents=True)
        (linked_track / "tracks/track.wav").symlink_to(outside)
        (linked_track / "music.json").write_text(json.dumps({
            "tracks": [{"music_id": "track_001", "file": "tracks/track.wav"}],
        }), encoding="utf-8")

        for unsafe in (linked_library, linked_manifest, escaped, linked_track):
            with self.subTest(path=unsafe.name):
                self.assertEqual(
                    self._run(music_library=unsafe, runner=lambda child, music_library: [])["status"],
                    "blocked",
                )

    def test_run_rejects_tampered_state_mapping(self):
        self._start_blocked_batch()
        state_path = self.batch / "audio/batch_state.json"
        state = json.loads(state_path.read_text())
        state["slots"][0]["child_job"] = "audio/voices/slot_002/attempt_001"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        calls = []

        result = self._run(runner=lambda child, music_library: calls.append(child) or [])

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(calls, [])

    def test_invalid_attempt_name_blocks_fallback_allocation(self):
        self._planned_batch_with_fallbacks()
        (self.batch / "audio/voices/slot_004/not-an-attempt").mkdir()

        result = self._run(runner=lambda child, music_library: (
            ["candidate technical failure"]
            if json.loads((child / "audio/input_manifest.json").read_text())["voice_id"] == "af_nicole"
            else []
        ))

        self.assertEqual(result["status"], "blocked")
        self.assertFalse((self.batch / "audio/voices/slot_004/attempt_002").exists())

    def test_run_does_not_reuse_cross_slot_fallback(self):
        planned = self._planned_batch_with_fallbacks()
        self._seed_pending_state()
        foreign = self.batch / "audio/voices/slot_005/attempt_002"
        shutil.copytree(self.batch / "audio/voices/slot_004/attempt_001", foreign)
        manifest_path = foreign / "audio/input_manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["voice_id"] = planned["fallback_voice_ids"][0]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        result = self._run(runner=lambda child, music_library: (
            ["candidate technical failure"]
            if json.loads((child / "audio/input_manifest.json").read_text())["voice_id"] == "af_nicole"
            else []
        ))

        self.assertEqual(result["status"], "completed")
        self.assertTrue((self.batch / "audio/voices/slot_004/attempt_002").exists())
        self.assertEqual(result["successful_slots"][3]["child_job"], "audio/voices/slot_004/attempt_002")


class MultiVoiceCheckTests(_MultiVoiceChildFixture, unittest.TestCase):
    _run = MultiVoiceRunTests._run
    _add_voice = MultiVoiceRunTests._add_voice
    _planned_batch_with_fallbacks = MultiVoiceRunTests._planned_batch_with_fallbacks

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

    def _seed_successful_batch(self):
        plan = self._planned_batch_with_fallbacks()
        self._run(runner=lambda child, music_library: (
            ["candidate technical failure"]
            if json.loads((child / "audio/input_manifest.json").read_text())["voice_id"] == "af_nicole"
            else []
        ))
        state = json.loads((self.batch / "audio/batch_state.json").read_text())
        for slot in state["slots"]:
            child = self.batch / slot["child_job"]
            audio = child / "audio"
            timings = {
                "version": "1.0", "duration": 30.0, "duration_us": 30_000_000,
                "segments": [
                    {"segment_id": "seg_001", "start_us": 0, "end_us": 3_000_000, "duration_us": 3_000_000, "start": 0.0, "end": 3.0, "text": "Hook text."},
                    {"segment_id": "seg_002", "start_us": 3_240_000, "end_us": 9_000_000, "duration_us": 5_760_000, "start": 3.24, "end": 9.0, "text": "Product text."},
                    {"segment_id": "seg_003", "start_us": 9_240_000, "end_us": 14_000_000, "duration_us": 4_760_000, "start": 9.24, "end": 14.0, "text": "CTA text."},
                ],
            }
            words = {
                "version": "1.0", "method": "whisperx", "formal_export_allowed": True,
                "audio_sha256": "0" * 64, "script_sha256": sha256_file(child / "scripts/script.json"),
                "language": "en", "words": [
                    {"word_index": index, "segment_id": f"seg_{index + 1:03d}", "text": text, "start_us": index * 4_000_000, "end_us": index * 4_000_000 + 500_000, "confidence": 0.8 + index * 0.01}
                    for index, text in enumerate(("Hook", "Product", "CTA"))
                ],
            }
            (audio / "segments").mkdir(exist_ok=True)
            (audio / "voice.wav").write_bytes(f"voice:{slot['voice_id']}".encode())
            for segment in timings["segments"]:
                (audio / "segments" / f"{segment['segment_id']}.wav").write_bytes(
                    f"{slot['voice_id']}:{segment['segment_id']}".encode()
                )
            words["audio_sha256"] = sha256_file(audio / "voice.wav")
            (audio / "timings.json").write_text(json.dumps(timings), encoding="utf-8")
            (audio / "word_timings.json").write_text(json.dumps(words), encoding="utf-8")
            (audio / "captions.srt").write_text("synthetic captions\n", encoding="utf-8")
            (audio / "audio_report.md").write_text("synthetic report\n", encoding="utf-8")
            prepared_hashes = {
                "voice.wav": sha256_file(audio / "voice.wav"),
                "timings.json": sha256_file(audio / "timings.json"),
                "word_timings.json": sha256_file(audio / "word_timings.json"),
                "captions.srt": sha256_file(audio / "captions.srt"),
                **{
                    f"segments/{segment['segment_id']}.wav": sha256_file(audio / "segments" / f"{segment['segment_id']}.wav")
                    for segment in timings["segments"]
                },
            }
            prepared = audio / "prepared"
            prepared.mkdir(exist_ok=True)
            (prepared / "state.json").write_text(json.dumps({
                "version": "1.0", "fingerprint": hashlib.sha256(f"fingerprint-{slot['voice_id']}".encode()).hexdigest(),
                "script_sha256": sha256_file(child / "scripts/script.json"),
                "level": {"integrated_lufs": -16.0, "true_peak_db": -1.2},
                "voice_sha256": prepared_hashes["voice.wav"],
                "delivery": {
                    "resolved_speed": 1.0, "attempts": 1,
                    "required_timeline_wpm": 6.0, "measured_articulation_wpm": 12.0,
                    "pause_profile": next(item["profile"] for item in plan["slots"] if item["slot_id"] == slot["slot_id"]),
                    "final_duration_us": 30_000_000,
                },
                "prepared_sha256": prepared_hashes,
            }), encoding="utf-8")
        return plan, state

    def _check(self):
        with (
            patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path),
            patch("tiktok_remix.multi_voice.check_audio", return_value=[]),
        ):
            return check_multi_voice(self.batch)

    def _write(self):
        with (
            patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path),
            patch("tiktok_remix.multi_voice.check_audio", return_value=[]),
        ):
            return write_multi_voice_evidence(self.batch)

    def test_check_is_read_only_and_writer_is_deterministic_schema_valid(self):
        plan, _ = self._seed_successful_batch()
        before = {str(path.relative_to(self.batch)): path.read_bytes() for path in self.batch.rglob("*") if path.is_file()}

        self.assertEqual(self._check(), [])
        after = {str(path.relative_to(self.batch)): path.read_bytes() for path in self.batch.rglob("*") if path.is_file()}
        self.assertEqual(after, before)

        first = self._write()
        matrix_path = self.batch / "audio/technical_matrix.json"
        page_path = self.batch / "reviews/gate_04/index.html"
        first_bytes = (matrix_path.read_bytes(), page_path.read_bytes())
        second = self._write()
        self.assertEqual(first, second)
        self.assertEqual(first_bytes, (matrix_path.read_bytes(), page_path.read_bytes()))
        self.assertTrue(schema_matches(first["technical_matrix"], json.loads((ROOT / "schemas/technical-matrix.schema.json").read_text())))
        self.assertEqual(first["technical_matrix"]["plan_sha256"], plan["plan_sha256"])
        self.assertEqual(first["technical_matrix"]["gate4_status"], "gate4_pending")
        self.assertFalse((self.batch / "reviews/gate_04/decision.json").exists())

    def test_rows_only_include_completed_slots_and_reuse_formal_role_segments(self):
        _, state = self._seed_successful_batch()
        result = self._write()["technical_matrix"]

        self.assertEqual(len(result["rows"]), 5)
        self.assertNotIn("af_nicole", [row["voice_id"] for row in result["rows"]])
        self.assertIn("af_nicole", [row["voice_id"] for row in result["failed_attempts"]])
        for row in result["rows"]:
            self.assertEqual(row["playback"]["full"], f"{row['child_job']}/audio/voice.wav")
            self.assertTrue(row["playback"]["product"].endswith("/audio/segments/seg_002.wav"))
            self.assertTrue(row["playback"]["cta"].endswith("/audio/segments/seg_003.wav"))

    def test_check_aggregates_multiple_malformed_child_documents(self):
        _, state = self._seed_successful_batch()
        for slot, name in zip(state["slots"][:2], ("timings.json", "word_timings.json")):
            (self.batch / slot["child_job"] / "audio" / name).write_text("{", encoding="utf-8")

        errors = self._check()

        self.assertTrue(any("slot_001" in error and "timings.json" in error for error in errors), errors)
        self.assertTrue(any("slot_002" in error and "word_timings.json" in error for error in errors), errors)

    def test_check_aggregates_child_check_exceptions_and_rejects_stale_generated_evidence(self):
        _, state = self._seed_successful_batch()
        self._write()
        first = self.batch / state["slots"][0]["child_job"]
        with (
            patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path),
            patch("tiktok_remix.multi_voice.check_audio", side_effect=RuntimeError("probe crashed")),
        ):
            self.assertIn("audio check failed", "\n".join(check_multi_voice(self.batch)))
        matrix_path = self.batch / "audio/technical_matrix.json"
        matrix = json.loads(matrix_path.read_text())
        matrix["rows"][0]["speed"] = 1.1
        matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
        self.assertIn("technical matrix is stale", "\n".join(self._check()))

    def test_check_rejects_tampered_formal_asset_and_wrong_success_count(self):
        _, state = self._seed_successful_batch()
        child = self.batch / state["slots"][0]["child_job"]
        segment = child / "audio/segments/seg_001.wav"
        original = segment.read_bytes()
        segment.write_bytes(b"tampered")
        self.assertIn("formal segment hash mismatch", "\n".join(self._check()))

        segment.write_bytes(original)
        state = json.loads((self.batch / "audio/batch_state.json").read_text())
        state["status"] = "running"
        state["slots"][-1]["status"] = "failed"
        state["voices"][state["slots"][-1]["candidate_index"]]["status"] = "failed"
        (self.batch / "audio/batch_state.json").write_text(json.dumps(state), encoding="utf-8")
        self.assertIn("successful slot count", "\n".join(self._check()))

    def test_check_rejects_child_input_and_formal_asset_drift(self):
        _, state = self._seed_successful_batch()
        child = self.batch / state["slots"][0]["child_job"]
        cases = (
            ("target duration", child / "scripts/script.json", lambda document: document.update(target_duration=36.5), "existing child input differs"),
            ("voice asset", child / "templates/audio.json", lambda document: document["tts"]["voice_asset"].update(sha256="f" * 64), "existing child input differs"),
            ("profile", child / "templates/audio.json", lambda document: document["delivery"].update(pause_profile="warm"), "existing child input differs"),
            ("script SHA", child / "audio/input_manifest.json", lambda document: document.update(script_sha256="f" * 64), "existing child input differs"),
            ("voice", child / "audio/voice.wav", lambda _: None, "formal asset hash mismatch"),
            ("timings", child / "audio/timings.json", lambda document: document.update(tampered=True), "formal asset hash mismatch"),
            ("word timings", child / "audio/word_timings.json", lambda document: document.update(tampered=True), "formal asset hash mismatch"),
            ("captions", child / "audio/captions.srt", lambda _: None, "formal asset hash mismatch"),
            ("segment", child / "audio/segments/seg_001.wav", lambda _: None, "formal segment hash mismatch"),
        )
        originals = {path: path.read_bytes() for _, path, _, _ in cases}

        for name, path, mutate, expected in cases:
            with self.subTest(name=name):
                if path.suffix == ".json":
                    document = json.loads(originals[path])
                    mutate(document)
                    path.write_text(json.dumps(document), encoding="utf-8")
                else:
                    path.write_bytes(b"tampered")
                self.assertIn(expected, "\n".join(self._check()))
                path.write_bytes(originals[path])

    def test_decision_binds_target_wording_date_slot_voice_and_current_voice_sha(self):
        plan, state = self._seed_successful_batch()
        written = self._write()
        matrix = written["technical_matrix"]
        matrix_path = self.batch / "audio/technical_matrix.json"
        matrix_before = matrix_path.read_bytes()
        decision = {
            "version": "1.0", "decision": "approved", "target_count": plan["target_count"],
            "user_wording": "Gate 4 通过，五条全部通过", "review_date": "2026-08-13",
            "plan_sha256": plan["plan_sha256"],
            "technical_matrix_sha256": sha256_file(matrix_path),
            "voices": [
                {"slot_id": row["slot_id"], "voice_id": row["voice_id"], "voice_sha256": row["formal_sha256"]["voice"]}
                for row in matrix["rows"]
            ],
            "evidence_refs": ["reviews/gate_04/index.html"],
        }
        decision_path = self.batch / "reviews/gate_04/decision.json"
        decision_path.write_text(json.dumps(decision), encoding="utf-8")
        self._write()
        self.assertEqual(matrix_path.read_bytes(), matrix_before)
        self.assertEqual(self._check(), [])

        first = self.batch / state["slots"][0]["child_job"] / "audio/voice.wav"
        first.write_bytes(b"changed approved voice")
        self.assertIn("Gate 4 approved voice hash mismatch", "\n".join(self._check()))

    def test_decision_drift_blocks(self):
        plan, _ = self._seed_successful_batch()
        matrix = self._write()["technical_matrix"]
        decision = {
            "version": "1.0", "decision": "approved", "target_count": plan["target_count"] + 1,
            "user_wording": "approved", "review_date": "2026-08-13",
            "plan_sha256": plan["plan_sha256"], "technical_matrix_sha256": "0" * 64,
            "voices": [{"slot_id": row["slot_id"], "voice_id": row["voice_id"], "voice_sha256": row["formal_sha256"]["voice"]} for row in matrix["rows"]],
            "evidence_refs": ["reviews/gate_04/index.html"],
        }
        decision_path = self.batch / "reviews/gate_04/decision.json"
        decision_path.write_text(json.dumps(decision), encoding="utf-8")
        self.assertIn("Gate 4 target count mismatch", "\n".join(self._check()))

    def test_decision_rejects_stale_matrix_or_plan_binding(self):
        plan, _ = self._seed_successful_batch()
        matrix = self._write()["technical_matrix"]
        matrix_path = self.batch / "audio/technical_matrix.json"
        decision = {
            "version": "1.0", "decision": "approved", "target_count": 5,
            "user_wording": "approved", "review_date": "2026-08-13",
            "plan_sha256": "0" * 64, "technical_matrix_sha256": "0" * 64,
            "voices": [{"slot_id": row["slot_id"], "voice_id": row["voice_id"], "voice_sha256": row["formal_sha256"]["voice"]} for row in matrix["rows"]],
            "evidence_refs": ["reviews/gate_04/index.html"],
        }
        (self.batch / "reviews/gate_04/decision.json").write_text(json.dumps(decision), encoding="utf-8")

        errors = "\n".join(self._check())

        self.assertIn("Gate 4 plan hash mismatch", errors)
        self.assertIn("Gate 4 technical matrix hash mismatch", errors)

    def test_evidence_paths_and_symlinks_are_aggregated_not_raised(self):
        self._seed_successful_batch()
        self._write()
        matrix = self.batch / "audio/technical_matrix.json"
        outside = self.batch.parent / "outside-matrix.json"
        matrix.replace(outside)
        matrix.symlink_to(outside)

        errors = self._check()

        self.assertTrue(errors)
        self.assertTrue(any("technical_matrix.json" in error for error in errors), errors)

    def test_product_and_cta_require_explicit_role_not_material_category(self):
        script = json.loads(self.script_path.read_text())
        del script["segments"][1]["role"]
        self.script_path.write_text(json.dumps(script), encoding="utf-8")
        self.rewrite_plan()
        self._seed_successful_batch()

        with self.assertRaisesRegex(ValueError, "Product role segment"):
            self._write()

    def test_writer_publish_failure_preserves_previous_evidence_group(self):
        self._seed_successful_batch()
        self._write()
        matrix = self.batch / "audio/technical_matrix.json"
        page = self.batch / "reviews/gate_04/index.html"
        before = matrix.read_bytes(), page.read_bytes()
        from tiktok_remix.multi_voice import _publish_evidence_group as real_publish

        def fail_second(staging, destinations, replace=None):
            calls = 0
            real_replace = Path.replace
            def failing_replace(source, target):
                nonlocal calls
                calls += 1
                if calls == 4:
                    raise OSError(errno.ENOSPC, "No space left on device")
                return real_replace(source, target)
            return real_publish(staging, destinations, replace=failing_replace)

        with patch("tiktok_remix.multi_voice._publish_evidence_group", side_effect=fail_second), self.assertRaises(OSError):
            self._write()

        self.assertEqual((matrix.read_bytes(), page.read_bytes()), before)

    def test_writer_rejects_directory_destination_without_moving_user_data(self):
        self._seed_successful_batch()
        matrix = self.batch / "audio/technical_matrix.json"
        matrix.mkdir()
        sentinel = matrix / "sentinel.txt"
        sentinel.write_text("keep", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "regular file"):
            self._write()

        self.assertTrue(matrix.is_dir())
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")

    def test_missing_product_role_blocks_writer(self):
        script = json.loads(self.script_path.read_text())
        script["segments"][1]["role"] = "Hook"
        self.script_path.write_text(json.dumps(script), encoding="utf-8")
        self.rewrite_plan()
        self._seed_successful_batch()

        with self.assertRaisesRegex(ValueError, "Product role segment"):
            self._write()

    def test_root_document_corruption_reports_without_guessing_children(self):
        self._seed_successful_batch()
        (self.batch / "audio/batch_state.json").write_text("{", encoding="utf-8")

        errors = self._check()

        self.assertTrue(any("batch_state.json" in error for error in errors), errors)
        self.assertFalse(any("slot_" in error for error in errors), errors)


class MultiVoiceHandoffTests(_MultiVoiceChildFixture, unittest.TestCase):
    _run = MultiVoiceCheckTests._run
    _add_voice = MultiVoiceCheckTests._add_voice
    _planned_batch_with_fallbacks = MultiVoiceCheckTests._planned_batch_with_fallbacks
    _seed_successful_batch = MultiVoiceCheckTests._seed_successful_batch
    _write = MultiVoiceCheckTests._write
    _check = MultiVoiceCheckTests._check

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

    def _approve(self):
        plan, state = self._seed_successful_batch()
        matrix = self._write()["technical_matrix"]
        matrix_path = self.batch / "audio/technical_matrix.json"
        decision = {
            "version": "1.0", "decision": "approved",
            "target_count": plan["target_count"],
            "user_wording": "Gate 4 通过，五条全部通过",
            "review_date": "2026-08-13", "plan_sha256": plan["plan_sha256"],
            "technical_matrix_sha256": sha256_file(matrix_path),
            "voices": [
                {"slot_id": row["slot_id"], "voice_id": row["voice_id"],
                 "voice_sha256": row["formal_sha256"]["voice"]}
                for row in matrix["rows"]
            ],
            "evidence_refs": ["reviews/gate_04/index.html"],
        }
        (self.batch / "reviews/gate_04/decision.json").write_text(
            json.dumps(decision), encoding="utf-8",
        )
        return plan, state, matrix

    def _build(self):
        with (
            patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path),
            patch("tiktok_remix.multi_voice.check_audio", return_value=[]),
        ):
            return build_audio_handoff(self.batch)

    def _load_for_remixer(self):
        with patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path):
            return load_audio_variants(self.batch, mode="voice_variant")

    def test_handoff_is_exact_current_approved_batch_and_byte_stable(self):
        plan, state, matrix = self._approve()

        first = self._build()
        path = self.batch / "audio/audio_handoff.json"
        first_bytes = path.read_bytes()
        second = self._build()

        self.assertEqual(first, second)
        with patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path):
            self.assertEqual(load_validated_audio_handoff(self.batch), first)
        self.assertEqual(path.read_bytes(), first_bytes)
        self.assertEqual(first["target_count"], plan["target_count"])
        self.assertEqual(first["plan_sha256"], plan["plan_sha256"])
        self.assertNotIn("af_nicole", [item["voice_id"] for item in first["assets"]])
        self.assertEqual([item["slot_id"] for item in first["assets"]], [item["slot_id"] for item in state["slots"]])
        for asset, row in zip(first["assets"], matrix["rows"]):
            self.assertEqual(asset["voice_sha256"], row["formal_sha256"]["voice"])
            self.assertEqual(asset["timings_sha256"], row["formal_sha256"]["timings"])
            self.assertEqual(asset["word_timings_sha256"], row["formal_sha256"]["word_timings"])

    def test_handoff_failure_does_not_create_or_overwrite(self):
        _, state, _ = self._approve()
        self._build()
        path = self.batch / "audio/audio_handoff.json"
        before = path.read_bytes()
        voice = self.batch / state["slots"][0]["child_job"] / "audio/voice.wav"
        voice.write_bytes(b"stale")

        with self.assertRaises(ValueError):
            self._build()

        self.assertEqual(path.read_bytes(), before)
        path.unlink()
        with self.assertRaises(ValueError):
            self._build()
        self.assertFalse(path.exists())

    def test_handoff_rejects_symlink_destination_and_child_escape(self):
        _, state, _ = self._approve()
        outside = self.batch.parent / "outside-handoff.json"
        outside.write_text("keep", encoding="utf-8")
        destination = self.batch / "audio/audio_handoff.json"
        destination.symlink_to(outside)
        with self.assertRaises(ValueError):
            self._build()
        self.assertEqual(outside.read_text(encoding="utf-8"), "keep")
        destination.unlink()

        child = self.batch / state["slots"][0]["child_job"]
        voice = child / "audio/voice.wav"
        real_voice = self.batch.parent / "outside-voice.wav"
        voice.replace(real_voice)
        voice.symlink_to(real_voice)
        with self.assertRaises(ValueError):
            self._build()

    def test_handoff_requires_current_approved_decision(self):
        self._approve()
        decision = self.batch / "reviews/gate_04/decision.json"
        approved = decision.read_bytes()
        decision.unlink()
        with self.assertRaises(ValueError):
            self._build()
        self.assertFalse((self.batch / "audio/audio_handoff.json").exists())

        decision.write_bytes(approved)
        payload = json.loads(decision.read_text())
        payload["decision"] = "rejected"
        decision.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaises(ValueError):
            self._build()
        self.assertFalse((self.batch / "audio/audio_handoff.json").exists())

    def test_consumer_rejects_schema_valid_state_and_child_input_identity_drift(self):
        _, state, _ = self._approve()
        self._build()
        fallback = next(slot for slot in state["slots"] if slot["attempt_id"] != "attempt_001")
        state_path = self.batch / "audio/batch_state.json"
        child = self.batch / fallback["child_job"]
        cases = {
            "queue_cursor": (state_path, lambda value: value.__setitem__("queue_cursor", 0)),
            "candidate_index": (state_path, lambda value: value["slots"][-1].__setitem__("candidate_index", 0)),
            "music_bound": (state_path, lambda value: value["slots"][-1].__setitem__("music_bound", False)),
            "voice_status": (state_path, lambda value: value["voices"][fallback["candidate_index"]].__setitem__("status", "pending")),
            "input_manifest": (child / "audio/input_manifest.json", lambda value: value.__setitem__("profile", "crisp")),
            "script": (child / "scripts/script.json", lambda value: value.__setitem__("script_id", "drifted")),
            "template": (child / "templates/audio.json", lambda value: value["tts"].__setitem__("voice", "af_heart")),
        }
        for name, (path, mutate) in cases.items():
            with self.subTest(name=name):
                before = path.read_bytes()
                payload = json.loads(before)
                mutate(payload)
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "multi-voice handoff"):
                    self._load_for_remixer()
                path.write_bytes(before)

        self.assertEqual(len(self._load_for_remixer()), 5)

    def _request_replacement(self, state, slot_index=1):
        matrix_path = self.batch / "audio/technical_matrix.json"
        matrix = json.loads(matrix_path.read_text())
        row = matrix["rows"][slot_index]
        decision = {
            "version": "1.0", "decision": "changes_requested",
            "target_count": matrix["target_count"],
            "user_wording": "replace this voice", "review_date": "2026-08-13",
            "plan_sha256": matrix["plan_sha256"],
            "technical_matrix_sha256": sha256_file(matrix_path),
            "voices": [{
                "slot_id": row["slot_id"], "voice_id": row["voice_id"],
                "voice_sha256": row["formal_sha256"]["voice"],
            }],
            "evidence_refs": ["reviews/gate_04/index.html"],
        }
        decision_path = self.batch / "reviews/gate_04/decision.json"
        decision_path.write_text(json.dumps(decision), encoding="utf-8")
        return row, decision_path

    def test_gate4_changes_requested_replaces_only_rejected_slot_and_returns_pending(self):
        plan, state, _ = self._approve()
        self._build()
        rejected, decision_path = self._request_replacement(state)
        with self.assertRaisesRegex(ValueError, "multi-voice handoff"):
            self._load_for_remixer()
        old_child = self.batch / rejected["child_job"]
        calls = []

        def regenerated(child, _library):
            calls.append(child)
            selection = (child / "audio/music_selection.json").read_bytes()
            manifest = (child / "audio/input_manifest.json").read_bytes()
            shutil.copytree(old_child / "audio", child / "audio", dirs_exist_ok=True)
            (child / "audio/music_selection.json").write_bytes(selection)
            (child / "audio/input_manifest.json").write_bytes(manifest)
            return []

        with patch("tiktok_remix.multi_voice.check_audio", return_value=[]):
            result = self._run(runner=regenerated)

        self.assertEqual(result["status"], "gate4_pending", result)
        self.assertEqual(len(calls), 1)
        current = json.loads((self.batch / "audio/batch_state.json").read_text())
        replaced = next(item for item in current["slots"] if item["slot_id"] == rejected["slot_id"])
        self.assertEqual(replaced["voice_id"], plan["fallback_voice_ids"][state["queue_cursor"]])
        original = next(item for item in current["voices"] if item["voice_id"] == rejected["voice_id"])
        self.assertEqual(original["status"], "human_rejected")
        matrix = json.loads((self.batch / "audio/technical_matrix.json").read_text())
        new_row = next(item for item in matrix["rows"] if item["slot_id"] == rejected["slot_id"])
        self.assertEqual(new_row["profile"], rejected["profile"])
        self.assertEqual(new_row["formal_sha256"]["music"], plan["music"]["sha256"])
        self.assertEqual(matrix["gate4_status"], "gate4_pending")
        self.assertFalse(decision_path.exists())
        self.assertFalse((self.batch / "audio/audio_handoff.json").exists())
        self.assertEqual(self._check(), [])

    def test_gate4_replacement_environment_failure_keeps_cursor_and_decision(self):
        _, state, _ = self._approve()
        _, decision_path = self._request_replacement(state)
        before = (self.batch / "audio/batch_state.json").read_bytes()
        with patch(
            "tiktok_remix.multi_voice._fallback_child",
            side_effect=PermissionError(errno.EACCES, "permission denied"),
        ), patch("tiktok_remix.multi_voice.check_audio", return_value=[]):
            result = self._run(runner=lambda _child, _library: [])

        self.assertEqual(result["status"], "environment_blocked", result)
        self.assertEqual((self.batch / "audio/batch_state.json").read_bytes(), before)
        self.assertTrue(decision_path.exists())

    def test_gate4_replacement_without_unused_fallback_blocks(self):
        _, state, _ = self._approve()
        state_path = self.batch / "audio/batch_state.json"
        exhausted = json.loads(state_path.read_text())
        exhausted["queue_cursor"] = 2
        exhausted["voices"][-1].update({"status": "failed", "reason": "unavailable"})
        state_path.write_text(json.dumps(exhausted), encoding="utf-8")
        _, decision_path = self._request_replacement(exhausted)

        with patch("tiktok_remix.multi_voice.check_audio", return_value=[]):
            result = self._run(runner=lambda _child, _library: [])

        self.assertEqual(result["status"], "blocked", result)
        self.assertIn("insufficient fallback voices", result["reason"])
        self.assertTrue(decision_path.exists())



class MultiVoiceAdoptionTests(_MultiVoiceChildFixture, unittest.TestCase):
    _run = MultiVoiceCheckTests._run
    _add_voice = MultiVoiceCheckTests._add_voice
    _planned_batch_with_fallbacks = MultiVoiceCheckTests._planned_batch_with_fallbacks
    _seed_successful_batch = MultiVoiceCheckTests._seed_successful_batch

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

    def test_completed_adoption_recovers_without_prepare_or_build(self):
        _, state = self._seed_successful_batch()
        records = []
        for slot in state["slots"]:
            child = self.batch / slot["child_job"]
            source = self.batch.parent / f"source_{slot['voice_id']}"
            child.replace(source)
            shutil.copytree(source, child, copy_function=os.link)
            records.append({
                "voice_id": slot["voice_id"], "source_job": source.name,
                "child_job": slot["child_job"],
                "files": {
                    str(path.relative_to(source)): sha256_file(path)
                    for path in source.rglob("*") if path.is_file()
                },
            })
        (self.batch / "audio/adoption_sources.json").write_text(json.dumps({
            "version": "1.0", "sources": records,
        }), encoding="utf-8")
        before = (self.batch / "audio/batch_state.json").read_bytes()

        with (
            patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path),
            patch("tiktok_remix.multi_voice.check_audio", return_value=[]),
            patch("tiktok_remix.multi_voice.prepare_audio", side_effect=AssertionError("must not prepare")),
            patch("tiktok_remix.multi_voice.build_audio", side_effect=AssertionError("must not build")),
        ):
            result = run_multi_voice(self.batch)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(result["successful_slots"]), 5)
        self.assertEqual((self.batch / "audio/batch_state.json").read_bytes(), before)

    def test_missing_adoption_record_does_not_bypass_child_input_identity(self):
        _, state = self._seed_successful_batch()
        records = []
        for slot in state["slots"]:
            child = self.batch / slot["child_job"]
            source = self.batch.parent / f"source_{slot['voice_id']}"
            child.replace(source)
            shutil.copytree(source, child, copy_function=os.link)
            records.append({
                "voice_id": slot["voice_id"], "source_job": source.name,
                "child_job": slot["child_job"],
                "files": {
                    str(path.relative_to(source)): sha256_file(path)
                    for path in source.rglob("*") if path.is_file()
                },
            })
        records.pop(0)
        (self.batch / "audio/adoption_sources.json").write_text(json.dumps({
            "version": "1.0", "sources": records,
        }), encoding="utf-8")
        child = self.batch / state["slots"][0]["child_job"]
        manifest = json.loads((child / "audio/input_manifest.json").read_text())
        manifest["profile"] = "warm"
        (child / "audio/input_manifest.json").write_text(json.dumps(manifest))

        with (
            patch("tiktok_remix.multi_voice.VOICE_CATALOG_PATH", self.catalog_path),
            patch("tiktok_remix.multi_voice.check_audio", return_value=[]),
        ):
            result = run_multi_voice(self.batch)

        self.assertEqual(result["status"], "blocked", result)


class VoiceCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        asset = root / "voices/af_bella.safetensors"
        asset.parent.mkdir()
        asset.write_bytes(b"x" * 522_339)
        self.catalog_path = root / "voice_catalog.json"
        self.catalog = {
            "version": "1.0",
            "asset_root": str(root),
            "voices": [
                {
                    "voice_id": "af_bella",
                    "filename": "voices/af_bella.safetensors",
                    "asset_sha256": sha256_file(asset),
                    "size_bytes": 522_339,
                    "language": "a",
                    "status": "enabled",
                    "upstream_labels": ["American Female"],
                    "evidence_refs": ["VOICES.md#af_bella"],
                },
                {
                    "voice_id": "af_disabled",
                    "filename": "voices/af_bella.safetensors",
                    "asset_sha256": sha256_file(asset),
                    "size_bytes": 522_339,
                    "language": "a",
                    "status": "disabled",
                    "disabled_reason": "not approved for this batch",
                    "upstream_labels": ["American Female"],
                    "evidence_refs": ["VOICES.md#af_disabled"],
                },
                {
                    "voice_id": "bf_bella",
                    "filename": "voices/af_bella.safetensors",
                    "asset_sha256": sha256_file(asset),
                    "size_bytes": 522_339,
                    "language": "b",
                    "status": "enabled",
                    "upstream_labels": ["British Female"],
                    "evidence_refs": ["VOICES.md#bf_bella"],
                },
                {
                    "voice_id": "af_bad_hash",
                    "filename": "voices/af_bella.safetensors",
                    "asset_sha256": "0" * 64,
                    "size_bytes": 522_339,
                    "language": "a",
                    "status": "enabled",
                    "upstream_labels": ["American Female"],
                    "evidence_refs": ["VOICES.md#af_bad_hash"],
                },
            ],
        }
        self.catalog_path.write_text(json.dumps(self.catalog), encoding="utf-8")

    def tearDown(self):
        self.temporary.cleanup()

    def test_catalog_schemas_accept_formal_examples_and_reject_context_free_traits(self):
        catalog = json.loads((ROOT / "skills/tiktok-audio-builder/references/voice_catalog.json").read_text())
        schema = json.loads((ROOT / "schemas/voice-catalog.schema.json").read_text())
        self.assertTrue(schema_matches(catalog, schema))
        invalid = json.loads(json.dumps(catalog))
        invalid["voices"][0]["traits"] = ["high_converting"]
        self.assertFalse(schema_matches(invalid, schema))

    def test_eligible_voices_rejects_bad_hash_disabled_language_and_excluded(self):
        module = load_voice_catalog_module()
        catalog = module.load_voice_catalog(self.catalog_path)
        selected = module.eligible_voices(catalog, language="a", excluded={"af_bella"})
        self.assertNotIn("af_bella", [item["voice_id"] for item in selected])
        self.assertTrue(all(item["status"] == "enabled" for item in selected))
        self.assertEqual(selected, [])

    def test_loader_rejects_invalid_catalog_identity(self):
        module = load_voice_catalog_module()

        invalid_cases = {
            "non-object": [],
            "duplicate-id": dict(self.catalog, voices=self.catalog["voices"][:1] * 2),
            "bad-hash": dict(self.catalog, voices=[dict(self.catalog["voices"][0], asset_sha256="g" * 64)]),
            "bad-language": dict(self.catalog, voices=[dict(self.catalog["voices"][0], language="")]),
            "bad-status": dict(self.catalog, voices=[dict(self.catalog["voices"][0], status="pending")]),
            "disabled-without-reason": dict(self.catalog, voices=[dict(self.catalog["voices"][0], status="disabled")]),
        }
        for name, invalid in invalid_cases.items():
            with self.subTest(name=name):
                self.catalog_path.write_text(json.dumps(invalid), encoding="utf-8")
                with self.assertRaises(ValueError):
                    module.load_voice_catalog(self.catalog_path)

    def test_catalog_read_permission_error_is_not_reclassified_as_invalid_input(self):
        module = load_voice_catalog_module()
        path_type = type(self.catalog_path)
        real_read_text = path_type.read_text

        def deny_catalog(path, *args, **kwargs):
            if path.resolve() == self.catalog_path.resolve():
                raise PermissionError(errno.EACCES, "permission denied", str(path))
            return real_read_text(path, *args, **kwargs)

        with patch.object(
            path_type, "read_text", autospec=True, side_effect=deny_catalog,
        ):
            with self.assertRaises(PermissionError):
                module.load_voice_catalog(self.catalog_path)

    def test_eligible_voices_filters_missing_and_mismatched_assets(self):
        module = load_voice_catalog_module()
        catalog = json.loads(json.dumps(self.catalog))
        catalog["voices"][0]["filename"] = "voices/missing.safetensors"
        catalog["voices"][2]["size_bytes"] = 1
        self.catalog_path.write_text(json.dumps(catalog), encoding="utf-8")

        selected = module.eligible_voices(
            module.load_voice_catalog(self.catalog_path), language="a", excluded=set(),
        )

        self.assertEqual(selected, [])

    def test_eligible_voices_returns_verified_asset(self):
        module = load_voice_catalog_module()

        selected = module.eligible_voices(
            module.load_voice_catalog(self.catalog_path), language="a", excluded=set(),
        )

        self.assertEqual([voice["voice_id"] for voice in selected], ["af_bella"])

    def test_all_multi_voice_schemas_accept_examples_and_reject_boundaries(self):
        digest = "a" * 64
        examples = {
            "multi-voice-plan": {
                "schema_version": "1.0.0", "revision": 1, "mode": "multi_voice",
                "language": "a", "target_count": 1, "script_sha256": digest,
                "target_duration_us": 30_000_000,
                "selection": {"strategy": "auto_with_manual_override", "seed": 1, "locked_voice_ids": [], "excluded_voice_ids": [], "preferred_voice_ids": []},
                "slot_profiles": ["balanced"],
                "delivery": {"slot_policy": "adaptive_total", "speed_min": 0.85, "speed_max": 1.2, "max_attempts": 3},
                "alignment": {"engine": "whisperx", "min_word_confidence": 0.5, "strict_word_order": True, "allow_estimated_fallback": False},
                "music": {"selection_policy": "fixed", "track_id": "track_001", "sha256": digest},
            },
            "voice-catalog": {
                "version": "1.0", "asset_root": ".tools/models",
                "voices": [{
                    "voice_id": "af_bella", "filename": "voices/af_bella.safetensors",
                    "asset_sha256": digest, "size_bytes": 522_339, "language": "a",
                    "status": "enabled", "upstream_labels": ["American English"],
                    "evidence_refs": ["VOICES.md#american-english"],
                }],
            },
            "candidate-voices": {
                "version": "1.0", "language": "a",
                "candidates": [{"voice_id": "af_bella", "status": "eligible"}],
            },
            "batch-state": {
                "version": "1.0", "batch_id": "batch_001", "status": "pending",
                "queue_cursor": 0,
                "slots": [{
                    "slot_id": "slot_001", "candidate_index": 0,
                    "voice_id": "af_bella", "attempt_id": "attempt_001",
                    "child_job": "audio/voices/slot_001/attempt_001",
                    "music_bound": False,
                    "status": "pending",
                }],
                "voices": [{
                    "voice_id": "af_bella", "status": "failed",
                    "failure": {
                        "failure_code": "script_density_too_low",
                        "measured_speech_us": 22_525_000,
                        "speech_budget_us": 29_280_000,
                        "required_speed": 0.7693,
                        "speed_min": 0.85,
                        "speed_max": 1.2,
                        "target_duration_us": 30_480_000,
                        "suggested_action": "reopen_gate_02",
                    },
                }],
            },
            "technical-matrix": {
                "version": "1.0", "plan_sha256": digest, "target_count": 1,
                "gate4_status": "gate4_pending", "rows": [{
                    "slot_id": "slot_001", "voice_id": "af_bella", "profile": "balanced",
                    "child_job": "audio/voices/slot_001/attempt_001", "audio_check": "valid",
                    "speed": 1.0, "attempts": 1, "timeline_wpm": 100.0,
                    "articulation_wpm": 120.0, "speech_durations_us": [1000000],
                    "gaps_us": [], "tail_us": 100000, "word_count": 1,
                    "min_word_confidence": 0.9, "formal_export_allowed": True,
                    "loudness_lufs": -16.0, "true_peak_db": -1.2, "fingerprint": digest,
                    "voice_asset_sha256": digest,
                    "formal_sha256": {"voice": digest, "timings": digest, "word_timings": digest, "captions": digest, "segments": [{"segment_id": "seg_001", "sha256": digest}], "music": digest, "music_plan": digest},
                    "playback": {"full": "audio/voices/slot_001/attempt_001/audio/voice.wav", "product": "audio/voices/slot_001/attempt_001/audio/segments/seg_001.wav", "cta": "audio/voices/slot_001/attempt_001/audio/segments/seg_001.wav"},
                }], "failed_attempts": [],
            },
            "multi-voice-gate4-decision": {
                "version": "1.0", "decision": "approved", "target_count": 1,
                "user_wording": "approved", "review_date": "2026-08-13",
                "plan_sha256": digest, "technical_matrix_sha256": digest,
                "voices": [{"slot_id": "slot_001", "voice_id": "af_bella", "voice_sha256": digest}],
                "evidence_refs": ["reviews/gate_04/decision.md"],
            },
            "audio-handoff": {
                "version": "1.0", "status": "ready", "target_count": 1,
                "plan_sha256": digest, "technical_matrix_sha256": digest,
                "gate4_decision_sha256": digest,
                "assets": [{
                    "slot_id": "slot_001", "voice_id": "af_bella",
                    "voice_path": "audio/voices/slot_001/attempt_001/audio/voice.wav", "voice_sha256": digest,
                    "timings_path": "audio/voices/slot_001/attempt_001/audio/timings.json", "timings_sha256": digest,
                    "word_timings_path": "audio/voices/slot_001/attempt_001/audio/word_timings.json", "word_timings_sha256": digest,
                }],
            },
        }
        invalid = json.loads(json.dumps(examples))
        invalid["multi-voice-plan"]["target_count"] = True
        invalid["voice-catalog"]["voices"][0]["disabled_reason"] = "not disabled"
        invalid["candidate-voices"]["candidates"][0]["exclusion_reason"] = "not excluded"
        invalid["batch-state"]["voices"][0]["failure"]["suggested_action"] = "rewrite_script"
        invalid_failure_status = json.loads(json.dumps(examples))
        invalid_failure_status["batch-state"]["voices"][0]["status"] = "pending"
        invalid_failure_mappings = []
        for code, action in (
            ("script_density_too_low", "reopen_gate_03"),
            ("script_density_too_high", "reopen_gate_03"),
            ("adaptive_retry_exhausted", "reopen_gate_02"),
        ):
            changed = json.loads(json.dumps(examples["batch-state"]))
            changed["voices"][0]["failure"].update({
                "failure_code": code, "suggested_action": action,
            })
            invalid_failure_mappings.append(changed)
        invalid["technical-matrix"]["rows"][0].pop("formal_sha256")
        invalid["multi-voice-gate4-decision"]["voices"].append(dict(invalid["multi-voice-gate4-decision"]["voices"][0]))
        invalid["audio-handoff"].pop("technical_matrix_sha256")

        for name, example in examples.items():
            schema = json.loads((ROOT / f"schemas/{name}.schema.json").read_text())
            with self.subTest(schema=name, case="positive"):
                self.assertTrue(schema_matches(example, schema))
            with self.subTest(schema=name, case="negative"):
                self.assertFalse(schema_matches(invalid[name], schema))
        self.assertFalse(schema_matches(
            invalid_failure_status["batch-state"],
            json.loads((ROOT / "schemas/batch-state.schema.json").read_text()),
        ))
        schema = json.loads((ROOT / "schemas/batch-state.schema.json").read_text())
        for changed in invalid_failure_mappings:
            self.assertFalse(schema_matches(changed, schema))

    def test_multi_voice_document_validation_rejects_foreign_duplicate_and_unapproved_assets(self):
        module = load_voice_catalog_module()
        catalog = module.load_voice_catalog(self.catalog_path)
        plan = {
            "schema_version": "1.0.0", "revision": 1, "mode": "multi_voice",
            "language": "a", "target_count": 1, "script_sha256": "a" * 64,
            "target_duration_us": 30_000_000,
            "selection": {"strategy": "auto_with_manual_override", "seed": 1, "locked_voice_ids": [], "excluded_voice_ids": [], "preferred_voice_ids": []},
            "slot_profiles": ["balanced"],
            "delivery": {"slot_policy": "adaptive_total", "speed_min": 0.85, "speed_max": 1.2, "max_attempts": 3},
            "alignment": {"engine": "whisperx", "min_word_confidence": 0.5, "strict_word_order": True, "allow_estimated_fallback": False},
            "music": {"selection_policy": "fixed", "track_id": "track_001", "sha256": "a" * 64},
            "slots": [{"slot_id": "slot_001", "voice_id": "af_bella", "asset_sha256": catalog["voices"][0]["asset_sha256"], "profile": "balanced"}],
            "fallback_voice_ids": [],
            "voice_assets": {"af_bella": catalog["voices"][0]["asset_sha256"]},
            "catalog_sha256": sha256_file(self.catalog_path),
        }
        plan["plan_sha256"] = hashlib.sha256(
            json.dumps(plan, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        candidates = {"version": "1.0", "language": "a", "candidates": [{"voice_id": "af_bella", "status": "eligible"}]}
        batch_state = {
            "version": "1.0", "batch_id": plan["plan_sha256"], "status": "completed",
            "queue_cursor": 0,
            "slots": [{
                "slot_id": "slot_001", "candidate_index": 0,
                "voice_id": "af_bella", "attempt_id": "attempt_001",
                "child_job": "audio/voices/slot_001/attempt_001",
                "music_bound": True,
                "status": "completed",
            }],
            "voices": [{"voice_id": "af_bella", "status": "completed"}],
        }
        batch = self.catalog_path.parent / "batch"
        audio = batch / "audio/voices/slot_001/attempt_001/audio"
        audio.mkdir(parents=True)
        voice_path, timings_path, words_path = (
            audio / "voice.wav", audio / "timings.json", audio / "word_timings.json",
        )
        voice_path.write_bytes(b"voice")
        timings_path.write_text("{}", encoding="utf-8")
        words_path.write_text("{}", encoding="utf-8")
        asset_hashes = {
            "voice": sha256_file(voice_path), "timings": sha256_file(timings_path),
            "word_timings": sha256_file(words_path),
        }

        def matrix_row(voice_id="af_bella", slot_id="slot_001"):
            child = f"audio/voices/{slot_id}/attempt_001"
            return {
                "slot_id": slot_id, "voice_id": voice_id, "profile": "balanced",
                "child_job": child, "audio_check": "valid", "speed": 1.0,
                "attempts": 1, "timeline_wpm": 100.0, "articulation_wpm": 120.0,
                "speech_durations_us": [1_000_000], "gaps_us": [], "tail_us": 100_000,
                "word_count": 1, "min_word_confidence": 0.9,
                "formal_export_allowed": True, "loudness_lufs": -16.0,
                "true_peak_db": -1.2, "fingerprint": "a" * 64,
                "voice_asset_sha256": catalog["voices"][0]["asset_sha256"],
                "formal_sha256": {**asset_hashes, "captions": "a" * 64, "segments": [{"segment_id": "seg_001", "sha256": "a" * 64}], "music": "a" * 64, "music_plan": "a" * 64},
                "playback": {"full": f"{child}/audio/voice.wav", "product": f"{child}/audio/segments/seg_001.wav", "cta": f"{child}/audio/segments/seg_001.wav"},
            }

        matrix = {"version": "1.0", "plan_sha256": plan["plan_sha256"], "target_count": 1, "gate4_status": "human_approved", "rows": [matrix_row()], "failed_attempts": []}
        decision = {"version": "1.0", "decision": "approved", "target_count": 1, "user_wording": "approved", "review_date": "2026-08-13", "plan_sha256": plan["plan_sha256"], "technical_matrix_sha256": "a" * 64, "voices": [{"slot_id": "slot_001", "voice_id": "af_bella", "voice_sha256": asset_hashes["voice"]}], "evidence_refs": ["decision.md"]}
        decision_path = self.catalog_path.parent / "decision.json"
        matrix_path = self.catalog_path.parent / "matrix.json"
        matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
        decision["technical_matrix_sha256"] = sha256_file(matrix_path)
        decision_path.write_text(json.dumps(decision), encoding="utf-8")
        handoff = {
            "version": "1.0", "status": "ready", "target_count": 1,
            "plan_sha256": plan["plan_sha256"],
            "technical_matrix_sha256": sha256_file(matrix_path),
            "gate4_decision_sha256": sha256_file(decision_path),
            "assets": [{
                "slot_id": "slot_001", "voice_id": "af_bella",
                "voice_path": "audio/voices/slot_001/attempt_001/audio/voice.wav", "voice_sha256": asset_hashes["voice"],
                "timings_path": "audio/voices/slot_001/attempt_001/audio/timings.json", "timings_sha256": asset_hashes["timings"],
                "word_timings_path": "audio/voices/slot_001/attempt_001/audio/word_timings.json", "word_timings_sha256": asset_hashes["word_timings"],
            }],
        }

        module.validate_multi_voice_documents(
            catalog, plan=plan, candidates=candidates, batch_state=batch_state,
            technical_matrix=matrix, decision=decision, decision_path=decision_path,
            technical_matrix_path=matrix_path, handoff=handoff, catalog_path=self.catalog_path,
            batch_job_dir=batch,
        )

        planned_handoff = dict(plan, target_duration_us=36_500_000)
        planned_handoff["plan_sha256"] = hashlib.sha256(
            json.dumps(
                {key: value for key, value in planned_handoff.items() if key != "plan_sha256"},
                sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        module._validate_planned_plan(planned_handoff, catalog, self.catalog_path)

        def hashed_plan(**changes):
            changed = dict(plan, **changes)
            changed["plan_sha256"] = hashlib.sha256(json.dumps(
                {key: value for key, value in changed.items() if key != "plan_sha256"},
                sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
            return changed

        cases = {}
        cases["foreign-plan"] = {"plan": dict(plan, slots=[dict(plan["slots"][0], voice_id="af_unknown")])}
        cases["wrong-plan-hash"] = {"plan": dict(plan, plan_sha256="b" * 64)}
        cases["wrong-catalog-hash"] = {"plan": hashed_plan(catalog_sha256="b" * 64)}
        cases["wrong-slot-asset"] = {"plan": hashed_plan(slots=[dict(plan["slots"][0], asset_sha256="b" * 64)])}
        cases["wrong-slot-id"] = {"plan": hashed_plan(slots=[dict(plan["slots"][0], slot_id="slot_002")])}
        cases["wrong-slot-count"] = {"plan": hashed_plan(target_count=2)}
        cases["fallback-overlaps-slot"] = {"plan": hashed_plan(fallback_voice_ids=["af_bella"])}
        cases["unsupported-duration"] = {"plan": hashed_plan(target_duration_us=15_000_000)}
        cases["slot-profile-count"] = {"plan": hashed_plan(slot_profiles=[])}
        cases["slot-profile-mismatch"] = {"plan": hashed_plan(slots=[dict(plan["slots"][0], profile="crisp")])}
        cases["plan-candidate-language-mismatch"] = {"plan": dict(plan, language="b")}
        cases["duplicate-candidate"] = {"candidates": dict(candidates, candidates=candidates["candidates"] * 2)}
        cases["foreign-batch-state"] = {"batch_state": dict(batch_state, voices=[dict(batch_state["voices"][0], voice_id="af_unknown")])}
        cases["duplicate-batch-state"] = {"batch_state": dict(batch_state, voices=batch_state["voices"] * 2)}
        cases["duplicate-row"] = {"technical_matrix": dict(matrix, rows=matrix["rows"] * 2)}
        cases["matrix-plan-drift"] = {"technical_matrix": dict(matrix, plan_sha256="b" * 64)}
        cases["matrix-target-drift"] = {"technical_matrix": dict(matrix, target_count=2)}
        cases["matrix-voice-hash-drift"] = {"technical_matrix": dict(matrix, rows=[dict(matrix["rows"][0], formal_sha256=dict(matrix["rows"][0]["formal_sha256"], voice="b" * 64))])}
        cases["duplicate-asset"] = {"handoff": dict(handoff, assets=handoff["assets"] * 2)}
        cases["unapproved-asset"] = {"handoff": dict(handoff, assets=[dict(handoff["assets"][0], voice_id="bf_bella")])}
        cases["unapproved-decision"] = {"decision": dict(decision, decision="pending")}
        cases["excluded-candidate"] = {"candidates": dict(candidates, candidates=[dict(candidates["candidates"][0], status="excluded", exclusion_reason="review")])}
        cases["invalid-matrix"] = {"technical_matrix": dict(matrix, rows=[dict(matrix["rows"][0], audio_check="invalid")])}
        cases["wrong-decision-hash"] = {"handoff": dict(handoff, gate4_decision_sha256="b" * 64)}
        cases["wrong-matrix-hash"] = {"handoff": dict(handoff, technical_matrix_sha256="b" * 64)}
        cases["wrong-handoff-plan"] = {"handoff": dict(handoff, plan_sha256="b" * 64)}
        cases["wrong-handoff-target"] = {"handoff": dict(handoff, target_count=2)}
        cases["wrong-handoff-path"] = {"handoff": dict(handoff, assets=[dict(handoff["assets"][0], voice_path="../voice.wav")])}
        cases["wrong-handoff-realtime-hash"] = {"handoff": dict(handoff, assets=[dict(handoff["assets"][0], timings_sha256="b" * 64)])}
        cases["decision-document-mismatch"] = {"decision": dict(decision, evidence_refs=["other.md"])}
        cases["matrix-document-mismatch"] = {"technical_matrix": dict(matrix, rows=[dict(matrix["rows"][0], profile="crisp")])}
        defaults = {
            "plan": plan, "candidates": candidates, "batch_state": batch_state,
            "technical_matrix": matrix, "decision": decision,
            "decision_path": decision_path, "technical_matrix_path": matrix_path,
            "handoff": handoff, "catalog_path": self.catalog_path,
            "batch_job_dir": batch,
        }
        for name, changed in cases.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                module.validate_multi_voice_documents(catalog, **dict(defaults, **changed))

        missing_voice = dict(
            catalog["voices"][0], voice_id="af_missing",
            filename="voices/af_missing.safetensors",
        )
        wrong_size_voice = dict(
            catalog["voices"][0], voice_id="af_wrong_size", size_bytes=1,
        )
        forged_eligibility = {
            "disabled": (catalog, "af_disabled"),
            "language": (catalog, "bf_bella"),
            "bad-hash": (catalog, "af_bad_hash"),
            "missing": (dict(catalog, voices=catalog["voices"] + [missing_voice]), "af_missing"),
            "wrong-size": (dict(catalog, voices=catalog["voices"] + [wrong_size_voice]), "af_wrong_size"),
        }
        for name, (forged_catalog, voice_id) in forged_eligibility.items():
            forged_candidates = dict(
                candidates,
                candidates=candidates["candidates"] + [
                    {"voice_id": voice_id, "status": "eligible"},
                ],
            )
            with self.subTest(name=f"forged-{name}"), self.assertRaises(ValueError):
                module.validate_multi_voice_documents(
                    forged_catalog, **dict(defaults, candidates=forged_candidates),
                )

    def test_runtime_lives_in_audio_builder_skill_code_directory(self):
        runtime_path = ROOT / "skills" / "tiktok-audio-builder" / "code" / "audio.py"

        self.assertTrue(runtime_path.exists())
        spec = importlib.util.spec_from_file_location(
            "audio_builder_runtime_contract",
            runtime_path,
        )
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        self.assertEqual(
            module.build_timing_records(SCRIPT, [1.0, 2.0], pause_ms=120),
            [
                {
                    "segment_id": "seg_001",
                    "start_us": 0,
                    "end_us": 1_000_000,
                    "duration_us": 1_000_000,
                    "start": 0.0,
                    "end": 1.0,
                    "text": "First line.",
                },
                {
                    "segment_id": "seg_002",
                    "start_us": 1_120_000,
                    "end_us": 3_120_000,
                    "duration_us": 2_000_000,
                    "start": 1.12,
                    "end": 3.12,
                    "text": "Second line.",
                },
            ],
        )

    def test_music_plan_schema_defines_required_fields(self):
        schema = json.loads(
            (
                Path(__file__).parents[1]
                / "schemas"
                / "music-plan.schema.json"
            ).read_text()
        )

        self.assertEqual(
            set(schema["required"]),
            {"version", "script_id", "brief", "variants"},
        )
        pattern = schema["properties"]["variants"]["items"]["properties"][
            "variant_id"
        ]["pattern"]
        self.assertIsNone(re.fullmatch(pattern, "version_000"))
        self.assertIsNotNone(re.fullmatch(pattern, "version_001"))


class TimingTests(unittest.TestCase):
    def test_adaptive_plan_accepts_dynamic_duration_boundaries_and_rejects_outside(self):
        for target_us, measured_us in (
            (36_500_000, [7_060_000] * 5),
            (50_000_000, [9_760_000] * 5),
        ):
            policy = {
                "slot_policy": "adaptive_total",
                "target_duration_us": target_us,
                "pause_profile": "balanced",
                "inter_pause_us": [240_000] * 4,
                "target_tail_us": 240_000,
            }
            with self.subTest(target_us=target_us):
                plan = _adaptive_delivery_plan(
                    measured_us, 1.0, 0.85, 1.20, policy, 3,
                )
                self.assertTrue(plan["accepted"])
                self.assertEqual(sum(plan["slot_durations_us"]), target_us)

        for target_us in (29_999_999, 50_000_001):
            with self.subTest(target_us=target_us), self.assertRaisesRegex(
                ValueError, "duration",
            ):
                _adaptive_delivery_plan(
                    [5_800_000] * 5, 1.0, 0.85, 1.20,
                    {
                        "slot_policy": "adaptive_total",
                        "target_duration_us": target_us,
                        "pause_profile": "balanced",
                        "inter_pause_us": [240_000] * 4,
                        "target_tail_us": 240_000,
                    },
                    1,
                )

    def test_adaptive_timing_errors_accept_valid_starts_and_reject_pause_tampering(self):
        policy = {
            "slot_policy": "adaptive_total",
            "target_duration_us": 30_000_000,
            "pause_profile": "balanced",
            "inter_pause_us": [240_000] * 4,
            "target_tail_us": 240_000,
        }
        actual = [
            {"segment_id": f"seg_{index + 1:03d}", "start_us": start, "end_us": end}
            for index, (start, end) in enumerate((
                (0, 3_400_000), (3_640_000, 7_740_000),
                (7_980_000, 14_855_000), (15_095_000, 22_220_000),
                (22_460_000, 29_760_000),
            ))
        ]

        self.assertEqual(_delivery_timing_errors(policy, actual), [])
        shifted = [
            {**segment, "start_us": segment["start_us"] + 100_000,
             "end_us": segment["end_us"] + 100_000}
            for segment in actual
        ]
        self.assertIn(
            "adaptive timing first segment must start at 0",
            _delivery_timing_errors(policy, shifted),
        )
        actual[1]["start_us"] += 100_000
        self.assertIn(
            "adaptive timing gap does not match pause profile: seg_002",
            _delivery_timing_errors(policy, actual),
        )

    def test_adaptive_timing_errors_reject_tail_outside_range(self):
        policy = {
            "slot_policy": "adaptive_total",
            "target_duration_us": 30_000_000,
            "pause_profile": "balanced",
            "inter_pause_us": [240_000] * 4,
            "target_tail_us": 240_000,
        }
        actual = [
            {
                "segment_id": f"seg_{index + 1:03d}",
                "start_us": index * 5_000_000,
                "end_us": (index + 1) * 5_000_000,
            }
            for index in range(5)
        ]
        actual[-1]["end_us"] = 29_400_000

        self.assertIn(
            "adaptive tail is outside configured range",
            _delivery_timing_errors(policy, actual),
        )

    def test_adaptive_timing_errors_reject_bad_input_without_raising(self):
        policy = {
            "slot_policy": "adaptive_total",
            "target_duration_us": 30_000_000,
            "pause_profile": "balanced",
            "inter_pause_us": [240_000] * 4,
            "target_tail_us": 240_000,
        }
        actual = [
            {"segment_id": f"seg_{index + 1:03d}", "start_us": 0, "end_us": 1}
            for index in range(5)
        ]
        actual[1] = "not-an-object"
        self.assertIn(
            "timing segment is not an object: 2",
            _delivery_timing_errors(policy, actual),
        )
        actual[1] = {"segment_id": "seg_002", "start_us": 1, "end_us": "bad"}
        self.assertIn(
            "timing end_us is invalid: seg_002",
            _delivery_timing_errors(policy, actual),
        )
        self.assertEqual(
            _delivery_timing_errors({**policy, "slot_policy": "fixed"}, actual),
            [],
        )
        self.assertEqual(
            _delivery_timing_errors({**policy, "slot_policy": "other"}, actual),
            ["delivery slot_policy is invalid"],
        )

    def test_adaptive_plan_reuses_total_slack_across_segments(self):
        policy = {
            "slot_policy": "adaptive_total",
            "target_duration_us": 30_000_000,
            "pause_profile": "balanced",
            "inter_pause_us": [240_000] * 4,
            "target_tail_us": 240_000,
        }
        plan = _adaptive_delivery_plan(
            [3_400_000, 4_100_000, 6_875_000, 7_125_000, 7_300_000],
            1.0,
            0.85,
            1.20,
            policy,
            3,
        )

        self.assertTrue(plan["accepted"])
        self.assertEqual(plan["segment_padding_us"][:4], [240_000] * 4)
        self.assertEqual(sum(plan["slot_durations_us"]), 30_000_000)
        self.assertGreaterEqual(plan["segment_padding_us"][-1], 0)
        self.assertLessEqual(plan["segment_padding_us"][-1], 500_000)

    def test_adaptive_plan_requests_one_global_speed(self):
        policy = {
            "slot_policy": "adaptive_total",
            "target_duration_us": 30_000_000,
            "pause_profile": "warm",
            "inter_pause_us": [300_000, 450_000, 300_000, 450_000],
            "target_tail_us": 300_000,
        }

        plan = _adaptive_delivery_plan(
            [4_000_000, 5_000_000, 7_000_000, 8_000_000, 5_000_000],
            1.0,
            0.85,
            1.20,
            policy,
            1,
        )

        self.assertFalse(plan["accepted"])
        self.assertEqual(plan["next_speed"], 1.0284)

    def test_adaptive_plan_reports_low_script_density_as_structured_failure(self):
        policy = {
            "slot_policy": "adaptive_total",
            "target_duration_us": 30_480_000,
            "pause_profile": "balanced",
            "inter_pause_us": [240_000] * 4,
            "target_tail_us": 240_000,
        }

        with self.assertRaisesRegex(ValueError, "outside configured bounds") as caught:
            _adaptive_delivery_plan(
                [4_505_000] * 5, 1.0, 0.85, 1.20, policy, 1,
            )

        self.assertEqual(caught.exception.failure, {
            "failure_code": "script_density_too_low",
            "measured_speech_us": 22_525_000,
            "speech_budget_us": 29_280_000,
            "required_speed": 0.7693,
            "speed_min": 0.85,
            "speed_max": 1.20,
            "target_duration_us": 30_480_000,
            "suggested_action": "reopen_gate_02",
        })

    def test_adaptive_plan_reports_high_script_density_as_structured_failure(self):
        policy = {
            "slot_policy": "adaptive_total",
            "target_duration_us": 30_000_000,
            "pause_profile": "balanced",
            "inter_pause_us": [240_000] * 4,
            "target_tail_us": 240_000,
        }

        with self.assertRaisesRegex(ValueError, "outside configured bounds") as caught:
            _adaptive_delivery_plan(
                [7_000_000] * 5, 1.0, 0.85, 1.20, policy, 1,
            )

        self.assertEqual(caught.exception.failure, {
            "failure_code": "script_density_too_high",
            "measured_speech_us": 35_000_000,
            "speech_budget_us": 28_800_000,
            "required_speed": 1.2153,
            "speed_min": 0.85,
            "speed_max": 1.20,
            "target_duration_us": 30_000_000,
            "suggested_action": "reopen_gate_02",
        })

    def test_adaptive_plan_reports_exhausted_speed_corrections_as_structured_failure(self):
        policy = {
            "slot_policy": "adaptive_total",
            "target_duration_us": 30_000_000,
            "pause_profile": "balanced",
            "inter_pause_us": [240_000] * 4,
            "target_tail_us": 240_000,
        }

        with self.assertRaisesRegex(ValueError, "after 2 speed corrections") as caught:
            _adaptive_delivery_plan(
                [5_700_000] * 5, 1.0, 0.85, 1.20, policy, 3,
            )

        self.assertEqual(caught.exception.failure, {
            "failure_code": "adaptive_retry_exhausted",
            "measured_speech_us": 28_500_000,
            "speech_budget_us": 28_800_000,
            "required_speed": 0.9896,
            "speed_min": 0.85,
            "speed_max": 1.20,
            "target_duration_us": 30_000_000,
            "suggested_action": "reopen_gate_03",
        })

    def test_adaptive_plan_rejects_invalid_inputs(self):
        policy = {
            "slot_policy": "adaptive_total",
            "target_duration_us": 30_000_000,
            "pause_profile": "balanced",
            "inter_pause_us": [240_000] * 4,
            "target_tail_us": 240_000,
        }
        cases = (
            (None, 1.0, 0.85, 1.20, policy, 1, "duration count"),
            ([6_000_000] * 4 + [True], 1.0, 0.85, 1.20, policy, 1, "duration"),
            ([6_000_000] * 5, float("nan"), 0.85, 1.20, policy, 1, "current speed"),
            ([6_000_000] * 5, 1.0, 0.84, 1.20, policy, 1, "speed bounds"),
            ([6_000_000] * 5, 1.0, 0.85, 1.20, None, 1, "delivery policy"),
            ([6_000_000] * 5, 1.0, 0.85, 1.20, {**policy, "pause_profile": []}, 1, "pause profile"),
            ([6_000_000] * 5, 1.0, 0.85, 1.20, policy, True, "attempt"),
        )
        for measured, current, minimum, maximum, value, attempt, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(
                ValueError, message,
            ):
                _adaptive_delivery_plan(
                    measured, current, minimum, maximum, value, attempt,
                )

    def test_adaptive_plan_requires_integer_policy_microseconds(self):
        policy = {
            "slot_policy": "adaptive_total",
            "target_duration_us": 30_000_000,
            "pause_profile": "balanced",
            "inter_pause_us": [240_000] * 4,
            "target_tail_us": 240_000,
        }
        for field, value, message in (
            ("inter_pause_us", [240_000.0] * 4, "pause profile"),
            ("target_duration_us", 30_000_000.0, "target duration"),
            ("target_tail_us", 240_000.0, "pause profile"),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(
                ValueError, message,
            ):
                _adaptive_delivery_plan(
                    [3_400_000, 4_100_000, 6_875_000, 7_125_000, 7_300_000],
                    1.0, 0.85, 1.20, {**policy, field: value}, 1,
                )

    def test_adaptive_plan_rejects_attempt_after_third(self):
        policy = {
            "slot_policy": "adaptive_total",
            "target_duration_us": 30_000_000,
            "pause_profile": "balanced",
            "inter_pause_us": [240_000] * 4,
            "target_tail_us": 240_000,
        }
        with self.assertRaisesRegex(ValueError, "attempt"):
            _adaptive_delivery_plan(
                [3_400_000, 4_100_000, 6_875_000, 7_125_000, 7_300_000],
                1.0, 0.85, 1.20, policy, 4,
            )

    def test_timings_use_integer_microseconds_and_are_monotonic(self):
        result = build_timing_records(SCRIPT, [1.25, 0.75], pause_ms=120)

        self.assertEqual(result[0]["start_us"], 0)
        self.assertEqual(result[0]["end_us"], 1_250_000)
        self.assertEqual(result[0]["duration_us"], 1_250_000)
        self.assertEqual(result[1]["start_us"], 1_370_000)
        self.assertIsInstance(result[1]["end_us"], int)

    def test_legacy_integer_durations_are_seconds(self):
        result = build_timing_records(SCRIPT, [1, 2], pause_ms=120)

        self.assertEqual(result[0]["duration_us"], 1_000_000)
        self.assertEqual(result[1]["end_us"], 3_120_000)

    def test_v2_durations_us_keyword_is_exact(self):
        result = build_timing_records(
            SCRIPT, durations_us=[1_250_001, 749_999], pause_us=120_001,
        )

        self.assertEqual(result[0]["end_us"], 1_250_001)
        self.assertEqual(result[1]["start_us"], 1_370_002)

    def test_render_srt_accepts_pure_v2_microsecond_segments(self):
        self.assertEqual(
            render_srt([{
                "segment_id": "seg_001", "start_us": 125_000,
                "end_us": 1_250_000, "duration_us": 1_125_000,
                "text": "V2 only.",
            }]),
            "1\n00:00:00,125 --> 00:00:01,250\nV2 only.\n",
        )

    def test_render_srt_keeps_pure_legacy_second_segments(self):
        self.assertEqual(
            render_srt([{
                "segment_id": "seg_001", "start": 0.125,
                "end": 1.25, "text": "Legacy only.",
            }]),
            "1\n00:00:00,125 --> 00:00:01,250\nLegacy only.\n",
        )

    def test_builds_ordered_timings_from_measured_durations(self):
        result = build_timing_records(SCRIPT, [1.0, 2.0], pause_ms=120)

        self.assertEqual(
            result,
            [
                {
                    "segment_id": "seg_001",
                    "start_us": 0,
                    "end_us": 1_000_000,
                    "duration_us": 1_000_000,
                    "start": 0.0,
                    "end": 1.0,
                    "text": "First line.",
                },
                {
                    "segment_id": "seg_002",
                    "start_us": 1_120_000,
                    "end_us": 3_120_000,
                    "duration_us": 2_000_000,
                    "start": 1.12,
                    "end": 3.12,
                    "text": "Second line.",
                },
            ],
        )


class V2AudioStageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        jobs = Path(self.temporary.name) / "jobs"
        jobs.mkdir()
        self.job = init_job(jobs, "audio_job")
        job = json.loads((self.job / "job.json").read_text())
        job["target_duration_us"] = 2_000_000
        job["templates"]["audio"] = "templates/audio.json"
        (self.job / "job.json").write_text(json.dumps(job))
        (self.job / "templates/audio.json").write_text(json.dumps({
            "tts": {"command": ["/usr/bin/true"], "model": "local", "voice": "voice", "language": "en-US", "speed": 1.1},
            "pause_ms": 120, "music_required": False, "instrumental_required": True,
            "allowed_licenses": ["CC0"],
        }))
        script = {
            "schema_version": "1.0.0", "artifact_id": "script", "job_id": "audio_job", "revision": 1,
            "generated_at": "2026-08-03T00:00:00Z", "produced_by": {"stage": "03_script", "module": "tiktok-script-builder", "version": "2.0.0"},
            "input_refs": [{"ref_type": "artifact", "ref_id": "product_facts", "revision": 1}, {"ref_type": "artifact", "ref_id": "materials", "revision": 1}, {"ref_type": "artifact", "ref_id": "proposal", "revision": 1}], "extensions": {},
            "version": "1.0", "script_id": "script_001", "template": "adaptive", "template_reason": "test", "language": "en-US", "target_duration_us": 2_000_000, "approved": True,
            "segments": [{"segment_id": "seg_001", "role": "CTA", "text": "Learn more.", "material_category": "CTA", "target_duration_us": 2_000_000, "highlight_text": "Learn more", "fact_refs": [], "visual_requirement": "product"}],
        }
        scene = {
            "schema_version": "1.0.0", "artifact_id": "scene_plan", "job_id": "audio_job", "revision": 1,
            "generated_at": "2026-08-03T00:00:00Z", "produced_by": {"stage": "04_scene_plan", "module": "tiktok-script-builder", "version": "2.0.0"},
            "input_refs": [{"ref_type": "artifact", "ref_id": "materials", "revision": 1}, {"ref_type": "artifact", "ref_id": "script", "revision": 1}], "extensions": {},
            "version": "1.0", "scene_plan_id": "scene_plan_001", "script_id": "script_001", "script_revision": 1, "target_duration_us": 2_000_000,
            "scenes": [{"scene_id": "scene_001", "segment_id": "seg_001", "fact_refs": [], "candidate_id": "candidate_0123456789abcdef", "source_id": "source_001", "source_range": {"start_us": 0, "end_us": 2_000_000}, "timeline_range": {"start_us": 0, "end_us": 2_000_000}, "visible_action": "product", "sound_anchor": {"kind": "VOICE", "cue": "cta", "at_us": 0}, "transition": {"in": "cut", "out": "cut"}, "keyframes": [], "effects": [], "stickers": [], "voice_delivery": {"pace": "fast", "emotion": "confident", "emphasis": "learn"}, "compliance_risks": [], "emotional_rhythm": "close"}],
        }
        for relative, payload in (("artifacts/03_script/script.json", script), ("artifacts/04_scene_plan/scene_plan.json", scene)):
            path = self.job / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload))
        audio = self.job / "audio/staged"
        audio.mkdir(parents=True)
        for name in ("voice.wav", "seg_001.wav", "music.wav", "sfx.wav"):
            with wave.open(str(audio / name), "wb") as stream:
                stream.setnchannels(1); stream.setsampwidth(2); stream.setframerate(8000); stream.writeframes(b"\0\0" * 8000)
        timings = build_timing_records(script, durations_us=[1_000_000], pause_us=120_000)
        (audio / "captions.srt").write_text(render_srt(timings))
        def asset(asset_id, kind, file, duration_us, **extra):
            path = self.job / file
            return {"asset_id": asset_id, "kind": kind, "file": file, "sha256": sha256_file(path), "duration_us": duration_us, **extra}
        plan = {
            "version": "1.0", "audio_plan_id": "audio_plan_001", "script_id": "script_001", "script_revision": 1,
            "scene_plan_id": "scene_plan_001", "scene_plan_revision": 1, "duration_us": 2_000_000, "pause_us": 120_000,
            "segments": [{"segment_id": "seg_001", "duration_us": 1_000_000}],
            "assets": [
                asset("voice_001", "voice", "audio/staged/voice.wav", 1_000_000, loudness_lufs=-16.0, true_peak_db=-1.0),
                asset("voice_seg_001", "voice_segment", "audio/staged/seg_001.wav", 1_000_000, segment_id="seg_001", loudness_lufs=-16.0, true_peak_db=-1.0),
                asset("caption_001", "caption", "audio/staged/captions.srt", 1_000_000),
                asset("music_001", "music", "audio/staged/music.wav", 1_000_000, loudness_lufs=-20.0, true_peak_db=-2.0, licensed=True, instrumental=True, license="CC0", license_url="https://license.example/cc0", title="Track", author="Author", attribution=None, source="external", source_page="https://music.example/track", direct_download_url="https://music.example/track.wav", retrieved_at="2026-08-03T00:00:00Z", source_start_us=0),
                asset("sfx_001", "sfx", "audio/staged/sfx.wav", 1_000_000, loudness_lufs=-18.0, true_peak_db=-1.5),
            ],
        }
        self.plan = plan
        (self.job / "inputs/audio_plan.json").write_text(json.dumps(plan))

    def tearDown(self):
        self.temporary.cleanup()

    def _write_wav(self, path, duration_us):
        write_pcm_wav(path, duration_us)

    def _set_approved_duration(self, duration_us):
        job_path = self.job / "job.json"
        job = json.loads(job_path.read_text(encoding="utf-8"))
        job["target_duration_us"] = duration_us
        job_path.write_text(json.dumps(job), encoding="utf-8")
        for relative in (
            "artifacts/03_script/script.json",
            "artifacts/04_scene_plan/scene_plan.json",
        ):
            path = self.job / relative
            document = json.loads(path.read_text(encoding="utf-8"))
            document["target_duration_us"] = duration_us
            if relative.startswith("artifacts/03_script"):
                document["segments"][0]["target_duration_us"] = duration_us
            else:
                scene = document["scenes"][0]
                for field in ("source_range", "timeline_range"):
                    scene[field]["end_us"] = duration_us
            path.write_text(json.dumps(document), encoding="utf-8")
        self.plan["duration_us"] = duration_us

    def _explicit_plan(self):
        plan = json.loads(json.dumps(self.plan))
        plan.update({
            "version": "1.1",
            "tts": {
                "command": ["/usr/bin/true"], "model": "local", "voice": "voice",
                "language": "en-US", "speed": 1.1,
            },
            "segments": [{
                "segment_id": "seg_001", "start_us": 0,
                "end_us": 1_000_000, "duration_us": 1_000_000,
            }],
        })
        plan.pop("pause_us")
        voice = self.job / "audio/staged/voice.wav"
        self._write_wav(voice, plan["duration_us"])
        plan["assets"][0].update(
            sha256=sha256_file(voice), duration_us=plan["duration_us"],
        )
        script_path = self.job / "artifacts/03_script/script.json"
        word_path = self.job / "audio/staged/word_timings.json"
        word_path.write_text(json.dumps({
            "version": "1.0", "method": "whisperx", "formal_export_allowed": True,
            "audio_sha256": sha256_file(voice),
            "script_sha256": sha256_file(script_path), "language": "en-US",
            "words": [
                {"word_index": 0, "segment_id": "seg_001", "text": "Learn", "start_us": 0, "end_us": 400_000, "confidence": 0.9},
                {"word_index": 1, "segment_id": "seg_001", "text": "more.", "start_us": 450_000, "end_us": 900_000, "confidence": 0.9},
            ],
        }), encoding="utf-8")
        plan["assets"].append({
            "asset_id": "word_timings_001", "kind": "word_timings",
            "file": "audio/staged/word_timings.json", "sha256": sha256_file(word_path),
            "duration_us": 0,
        })
        return plan

    @contextmanager
    def _approved_voice(self, plan):
        batch = self.job.parent / "approved_batch"
        audio = batch / "audio/voices/slot_001/attempt_001/audio"
        audio.mkdir(parents=True, exist_ok=True)
        approved_voice = audio / "voice.wav"
        approved_words = audio / "word_timings.json"
        approved_timings = audio / "timings.json"
        shutil.copyfile(self.job / "audio/staged/voice.wav", approved_voice)
        shutil.copyfile(self.job / "audio/staged/word_timings.json", approved_words)
        approved_timings.write_text(json.dumps({
            "version": "2.0", "duration_us": plan["duration_us"],
            "segments": [
                {**segment, "text": "Learn more."}
                for segment in plan["segments"]
            ],
        }), encoding="utf-8")
        plan["approved_voice"] = {
            "batch_job": "approved_batch", "slot_id": "slot_001",
            "voice_id": "voice",
        }
        (self.job / "inputs/audio_plan.json").write_text(
            json.dumps(plan), encoding="utf-8",
        )
        handoff = {
            "version": "1.0", "status": "ready", "target_count": 1,
            "plan_sha256": "1" * 64, "technical_matrix_sha256": "2" * 64,
            "gate4_decision_sha256": "3" * 64,
            "assets": [{
                "slot_id": "slot_001", "voice_id": "voice",
                "voice_path": approved_voice.relative_to(batch).as_posix(),
                "voice_sha256": sha256_file(approved_voice),
                "timings_path": approved_timings.relative_to(batch).as_posix(),
                "timings_sha256": sha256_file(approved_timings),
                "word_timings_path": approved_words.relative_to(batch).as_posix(),
                "word_timings_sha256": sha256_file(approved_words),
            }],
        }
        with (
            patch(
                "tiktok_remix.multi_voice.load_validated_audio_handoff",
                return_value=handoff,
            ),
        ):
            yield handoff

    def test_audio_plan_1_1_preserves_explicit_timings_and_manifest_word_asset(self):
        plan = self._explicit_plan()
        (self.job / "audio/staged/captions.srt").write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nLearn more.\n", encoding="utf-8",
        )
        caption = next(item for item in plan["assets"] if item["kind"] == "caption")
        caption["sha256"] = sha256_file(self.job / caption["file"])
        (self.job / "inputs/audio_plan.json").write_text(json.dumps(plan), encoding="utf-8")

        with self._approved_voice(plan), patch(
            "tiktok_remix.audio.approval_is_current", return_value=True,
        ):
            result = run_audio_stage(self.job)

        timings = json.loads((self.job / "artifacts/05_assets_audio/timings.json").read_text())
        manifest = json.loads((self.job / "artifacts/05_assets_audio/asset_manifest.json").read_text())
        word = next(item for item in manifest["assets"] if item["kind"] == "word_timings")
        self.assertEqual(timings["segments"][0], {
            "segment_id": "seg_001", "start_us": 0, "end_us": 1_000_000,
            "duration_us": 1_000_000, "text": "Learn more.",
        })
        self.assertEqual(timings["duration_us"], 2_000_000)
        self.assertTrue((self.job / word["file"]).is_file())
        self.assertFalse((self.job / "artifacts/05_assets_audio/word_timings.json").exists())
        self.assertFalse((self.job / "artifacts/05_assets_audio/audio_handoff.json").exists())
        self.assertEqual(result["status"], "completed")

    def test_audio_plan_1_1_publishes_36_5_second_approved_duration(self):
        self._set_approved_duration(36_500_000)
        plan = self._explicit_plan()

        with self._approved_voice(plan), patch(
            "tiktok_remix.audio.approval_is_current", return_value=True,
        ):
            result = run_audio_stage(self.job)

        audio_plan = json.loads(
            (self.job / "artifacts/05_assets_audio/audio_plan.json").read_text(),
        )
        timings = json.loads(
            (self.job / "artifacts/05_assets_audio/timings.json").read_text(),
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(audio_plan["duration_us"], 36_500_000)
        self.assertEqual(timings["duration_us"], 36_500_000)

    def test_audio_plan_1_1_rejects_any_approved_duration_mismatch(self):
        cases = (
            ("script", "artifacts/03_script/script.json"),
            ("scene plan", "artifacts/04_scene_plan/scene_plan.json"),
            ("audio plan", None),
        )
        for name, relative in cases:
            with self.subTest(name=name):
                self._set_approved_duration(36_500_000)
                if relative is not None:
                    path = self.job / relative
                    document = json.loads(path.read_text(encoding="utf-8"))
                    document["target_duration_us"] = 30_000_000
                    path.write_text(json.dumps(document), encoding="utf-8")
                plan = self._explicit_plan()
                if relative is None:
                    plan["duration_us"] = 30_000_000

                with self._approved_voice(plan):
                    issues = validate_audio_plan(self.job, plan)

                self.assertIn("duration_us does not match approved timeline", issues)

    def test_audio_plan_1_1_requires_current_approved_voice_identity(self):
        issues = validate_audio_plan(self.job, self._explicit_plan())

        self.assertTrue(
            any("approved multi-voice" in issue for issue in issues), issues,
        )

    def test_audio_plan_1_1_accepts_only_current_approved_voice_facts(self):
        plan = self._explicit_plan()

        with self._approved_voice(plan):
            self.assertEqual(validate_audio_plan(self.job, plan), [])

    def test_audio_plan_1_1_rejects_stale_approved_voice_bindings(self):
        cases = (
            ("slot", lambda plan, handoff: plan["approved_voice"].update(slot_id="slot_999")),
            ("voice", lambda plan, handoff: handoff["assets"][0].update(voice_sha256="0" * 64)),
            ("words", lambda plan, handoff: handoff["assets"][0].update(word_timings_sha256="0" * 64)),
            ("path", lambda plan, handoff: plan["approved_voice"].update(batch_job="../outside")),
        )
        for name, mutate in cases:
            with self.subTest(name=name):
                plan = self._explicit_plan()
                with self._approved_voice(plan) as handoff:
                    mutate(plan, handoff)
                    issues = validate_audio_plan(self.job, plan)
                self.assertTrue(
                    any("approved multi-voice" in issue for issue in issues), issues,
                )

    def test_audio_plan_1_1_rejects_invalid_explicit_clock_and_preserves_formal_group(self):
        (self.job / "artifacts/05_assets_audio").mkdir(parents=True)
        sentinel = self.job / "artifacts/05_assets_audio/sentinel.txt"
        sentinel.write_text("old", encoding="utf-8")
        cases = (
            ("extra", lambda segment: segment.__setitem__("extra", 1)),
            ("bool", lambda segment: segment.__setitem__("start_us", False)),
            ("nonzero", lambda segment: segment.__setitem__("start_us", 1)),
            ("reverse", lambda segment: segment.__setitem__("end_us", 0)),
            ("arithmetic", lambda segment: segment.__setitem__("duration_us", 999_999)),
            ("overflow", lambda segment: segment.__setitem__("end_us", 2_000_001)),
        )
        for name, mutate in cases:
            with self.subTest(name=name):
                plan = self._explicit_plan()
                mutate(plan["segments"][0])
                issues = validate_audio_plan(self.job, plan)
                self.assertTrue(any("segment" in issue or "timeline" in issue for issue in issues), issues)
                self.assertEqual(sentinel.read_text(encoding="utf-8"), "old")

    def test_audio_plan_1_1_rejects_template_tts_identity_mismatch(self):
        for field, value in (("voice", "wrong"), ("speed", 1.0)):
            with self.subTest(field=field):
                plan = self._explicit_plan()
                plan["tts"][field] = value
                self.assertTrue(any("TTS" in issue for issue in validate_audio_plan(self.job, plan)))

    def test_audio_plan_1_1_reports_invalid_total_duration_without_crashing(self):
        plan = self._explicit_plan()
        plan["duration_us"] = "bad"

        self.assertIn(
            "duration_us does not match approved timeline",
            validate_audio_plan(self.job, plan),
        )

    def test_gate_four_uses_explicit_gap_instead_of_scalar_pause(self):
        plan = self._explicit_plan()
        plan["segments"] = [
            {"segment_id": "seg_001", "start_us": 0, "end_us": 400_000, "duration_us": 400_000},
            {"segment_id": "seg_002", "start_us": 650_000, "end_us": 1_000_000, "duration_us": 350_000},
        ]
        formal = self.job / "artifacts/05_assets_audio"
        formal.mkdir(parents=True)
        (formal / "audio_plan.json").write_text(json.dumps(plan), encoding="utf-8")
        (formal / "timings.json").write_text(json.dumps({
            "version": "2.0", "duration_us": 2_000_000,
            "segments": [
                {**plan["segments"][0], "text": "One"},
                {**plan["segments"][1], "text": "Two"},
            ],
        }), encoding="utf-8")

        html = _gate_four_audio(self.job, "../../")

        self.assertIn("250000 µs", html)

    def test_stage_publishes_schema_bound_job_local_assets(self):
        with patch("tiktok_remix.audio.approval_is_current", return_value=True):
            result = run_audio_stage(self.job)

        self.assertEqual(result["status"], "completed")
        manifest = json.loads((self.job / "artifacts/05_assets_audio/asset_manifest.json").read_text())
        self.assertTrue(all(item["file"].startswith("artifacts/05_assets_audio/assets/") for item in manifest["assets"]))
        checkpoint = {"stage_id": "05_assets_audio", "outputs": result["outputs"], "validation": result["validation"]}
        self.assertTrue(_valid_outputs(self.job, checkpoint))
        html = _gate_four_audio(self.job, "../../")
        for value in ("完整口播", "可点击时间轴", "逐段试听", "停顿", "响度 / 峰值", "音乐候选与授权", "字幕", "审批摘要"):
            self.assertIn(value, html)
        for token in ("data-audio-target", "querySelectorAll(\"[data-audio-target]\")", "currentTime", ".play("):
            self.assertIn(token, html)

    def test_candidate_requires_declared_current_sha256(self):
        for value in (None, "bad", "0" * 64):
            with self.subTest(value=value):
                plan = json.loads(json.dumps(self.plan))
                if value is None:
                    plan["assets"][0].pop("sha256")
                else:
                    plan["assets"][0]["sha256"] = value
                issues = validate_audio_plan(self.job, plan)
                self.assertTrue(any("sha256" in issue or "hash mismatch" in issue for issue in issues), issues)

    def test_all_audio_kinds_are_measured_before_publish(self):
        for kind in ("voice", "voice_segment", "music", "sfx"):
            with self.subTest(kind=kind):
                plan = json.loads(json.dumps(self.plan))
                next(item for item in plan["assets"] if item["kind"] == kind)["duration_us"] = 1_200_000
                issues = validate_audio_plan(self.job, plan)
                self.assertTrue(any("measured duration" in issue for issue in issues), issues)

    def test_external_music_requires_complete_provenance(self):
        required = ("source", "source_page", "direct_download_url", "retrieved_at", "license", "license_url", "title", "author", "attribution")
        for field in required:
            with self.subTest(field=field):
                plan = json.loads(json.dumps(self.plan))
                music = next(item for item in plan["assets"] if item["kind"] == "music")
                music.pop(field)
                issues = validate_audio_plan(self.job, plan)
                self.assertTrue(any("music provenance" in issue for issue in issues), issues)

    def test_external_music_requires_instrumental_and_honors_template_lock(self):
        for value in (None, False):
            with self.subTest(value=value):
                plan = json.loads(json.dumps(self.plan))
                music = next(item for item in plan["assets"] if item["kind"] == "music")
                if value is None:
                    music.pop("instrumental")
                else:
                    music["instrumental"] = value
                issues = validate_audio_plan(self.job, plan)
                self.assertTrue(any("instrumental" in issue for issue in issues), issues)

    def test_stage_fails_closed_without_current_gate_three(self):
        with patch("tiktok_remix.audio.approval_is_current", return_value=False):
            with self.assertRaisesRegex(ValueError, "gate_03 approval is not current"):
                run_audio_stage(self.job)

    def test_rejects_duration_count_mismatch(self):
        with self.assertRaisesRegex(ValueError, "duration count"):
            build_timing_records(SCRIPT, [1.0])

    def test_renders_srt_from_timing_records(self):
        timings = build_timing_records(SCRIPT, [1.0, 2.0], pause_ms=120)

        self.assertEqual(
            render_srt(timings),
            "1\n"
            "00:00:00,000 --> 00:00:01,000\n"
            "First line.\n\n"
            "2\n"
            "00:00:01,120 --> 00:00:03,120\n"
            "Second line.\n",
        )


class MusicTests(unittest.TestCase):
    def test_filters_music_by_media_license_vocals_and_duration(self):
        tracks = [
            {
                "music_id": "ok",
                "file": "ok.wav",
                "duration": 20.0,
                "licensed": True,
                "license": "CC0",
                "instrumental": True,
                "moods": ["energetic"],
            },
            {
                "music_id": "unknown-license",
                "file": "unknown.wav",
                "duration": 20.0,
                "licensed": True,
                "license": "unknown",
                "instrumental": True,
                "moods": ["energetic"],
            },
            {
                "music_id": "vocal",
                "file": "vocal.wav",
                "duration": 20.0,
                "licensed": True,
                "license": "CC-BY",
                "instrumental": False,
                "moods": ["energetic"],
            },
            {
                "music_id": "short",
                "file": "short.wav",
                "duration": 3.0,
                "licensed": True,
                "license": "CC0",
                "instrumental": True,
                "moods": ["energetic"],
            },
        ]
        brief = {
            "instrumental_required": True,
            "minimum_track_duration": 8.0,
            "avoid": [],
        }

        accepted, rejected = eligible_music(
            tracks,
            brief,
            allowed_licenses={"CC0", "CC-BY"},
        )

        self.assertEqual([track["music_id"] for track in accepted], ["ok"])
        self.assertEqual(
            rejected,
            {
                "unknown-license": ["license not allowed"],
                "vocal": ["vocals not allowed"],
                "short": ["track too short"],
            },
        )

    def test_assigns_ranked_music_deterministically_without_duplicate_ranges(self):
        tracks = [
            {"music_id": "a", "file": "a.wav", "duration": 30.0},
            {"music_id": "b", "file": "b.wav", "duration": 30.0},
        ]
        rankings = [
            {"music_id": "missing", "score": 100, "reason": "invalid"},
            {"music_id": "a", "score": 87, "reason": "best semantic match"},
            {"music_id": "b", "score": 72, "reason": "useful alternative"},
        ]

        first = assign_music(tracks, rankings, variant_count=5, duration=10.0)
        second = assign_music(tracks, rankings, variant_count=5, duration=10.0)

        self.assertEqual(first, second)
        self.assertEqual(
            [item["variant_id"] for item in first],
            [f"version_{index:03}" for index in range(1, 6)],
        )
        self.assertEqual([item["music_id"] for item in first], ["a", "b", "a", "b", "a"])
        self.assertEqual(
            len({(item["music_id"], item["source_start"]) for item in first}),
            5,
        )
        self.assertEqual(first[0]["match_reason"], "best semantic match")

    def test_does_not_assign_music_shorter_than_narration(self):
        self.assertEqual(
            assign_music(
                [{"music_id": "short", "file": "short.wav", "duration": 9.0}],
                [{"music_id": "short", "score": 90, "reason": "good fit"}],
                variant_count=1,
                duration=10.0,
            ),
            [],
        )

    def test_hashing_does_not_modify_source(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "music.wav"
            source.write_bytes(b"source-audio")
            before = source.read_bytes()

            digest = sha256_file(source)

            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(
                digest,
                "2578ea4ee8aa86428a0bb186f0a10b576a608fe22921b8d903f684443b7fe170",
            )


class BuildTests(unittest.TestCase):
    def test_adaptive_prepare_cache_rebuilds_for_36_5_seconds_then_reuses_formal_words(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_five_segment_audio_job(Path(temp_dir))
            enable_alignment(job_dir)
            measurements = {"values": [5.76] * 5}
            audio_runner = duration_sensitive_runner(
                [], {1.0: measurements["values"], 0.9915: [7.06] * 5},
            )

            def runner(command, **kwargs):
                if "--segments-json" in command:
                    timings = json.loads(Path(
                        command[command.index("--segments-json") + 1]
                    ).read_text())
                    return mock_alignment(command, [
                        {
                            "word": f"word{index}",
                            "start": (segment["start_us"] + 100_000) / 1_000_000,
                            "end": (segment["start_us"] + 200_000) / 1_000_000,
                            "score": 0.9,
                        }
                        for index, segment in enumerate(timings["segments"])
                    ])
                return audio_runner(command, **kwargs)

            first = prepare_audio(job_dir, runner=runner, binary_check=lambda _: None)
            script_path = job_dir / "scripts/script.json"
            script = json.loads(script_path.read_text())
            script["target_duration"] = 36.5
            script_path.write_text(json.dumps(script), encoding="utf-8")
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings["delivery"]["target_duration_us"] = 36_500_000
            settings_path.write_text(json.dumps(settings), encoding="utf-8")
            measurements["values"][:] = [7.0] * 5

            rebuilt = prepare_audio(job_dir, runner=runner, binary_check=lambda _: None)
            words = json.loads((job_dir / "audio/prepared/word_timings.json").read_text())
            reused = prepare_audio(job_dir, runner=runner, binary_check=lambda _: None)

            self.assertFalse(first["cached"])
            self.assertFalse(rebuilt["cached"])
            self.assertTrue(reused["cached"])
            self.assertEqual(
                json.loads((job_dir / "audio/prepared/state.json").read_text())
                ["delivery"]["final_duration_us"],
                36_500_000,
            )
            self.assertEqual([word["text"] for word in words["words"]], [
                "word0", "word1", "word2", "word3", "word4",
            ])
            self.assertEqual([word["segment_id"] for word in words["words"]], [
                "seg_001", "seg_002", "seg_003", "seg_004", "seg_005",
            ])
            self.assertTrue(all(word["confidence"] >= 0.5 for word in words["words"]))
            self.assertTrue(all(
                word["start_us"] < word["end_us"] <= 36_500_000
                for word in words["words"]
            ))

    def test_adaptive_build_copies_prepared_timings_and_check_accepts_them(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_five_segment_audio_job(Path(temp_dir))
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner(
                    [
                        {"word": "word0", "start": 0.1, "end": 3.3, "score": 0.9},
                        {"word": "word1", "start": 3.7, "end": 7.6, "score": 0.9},
                        {"word": "word2", "start": 8.1, "end": 14.7, "score": 0.9},
                        {"word": "word3", "start": 15.2, "end": 22.1, "score": 0.9},
                        {"word": "word4", "start": 22.6, "end": 29.6, "score": 0.9},
                    ],
                    runner=duration_sensitive_runner(
                        [], {1.0: [3.4, 4.1, 6.875, 7.125, 7.3]},
                        voice_duration=30.0,
                    ),
                ),
                binary_check=lambda _: None,
            )
            prepared_timings = (job_dir / "audio/prepared/timings.json").read_bytes()
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []}),
            )

            build_audio(job_dir)

            self.assertEqual(
                (job_dir / "audio/timings.json").read_bytes(), prepared_timings,
            )
            durations = {
                "seg_001.wav": 3.4,
                "seg_002.wav": 4.1,
                "seg_003.wav": 6.875,
                "seg_004.wav": 7.125,
                "seg_005.wav": 7.3,
            }
            self.assertEqual(
                check_audio(
                    job_dir,
                    probe=lambda path: 30.0 if path.name == "voice.wav" else durations[path.name],
                    level_probe=valid_level_probe,
                ),
                [],
            )
            self.assertIn(
                "adaptive voice duration does not match approved duration",
                check_audio(
                    job_dir,
                    probe=lambda path: 29.951 if path.name == "voice.wav" else durations[path.name],
                    level_probe=valid_level_probe,
                ),
            )
            state_path = job_dir / "audio/prepared/state.json"
            state = json.loads(state_path.read_text())
            state["model"] = "tampered-model"
            state_path.write_text(json.dumps(state))
            with self.assertRaisesRegex(
                RuntimeError, "^prepared narration state changed$",
            ):
                build_audio(job_dir)

    def test_adaptive_total_prepare_build_and_check_preserve_approved_duration(self):
        cases = (
            ("crisp", 36_500_000, [7_000_000] * 4 + [7_900_000], [120_000] * 5),
            ("balanced", 36_500_000, [7_000_000] * 4 + [7_300_000], [240_000] * 5),
            ("warm", 36_500_000, [6_900_000] * 4 + [7_100_000],
             [300_000, 450_000, 300_000, 450_000, 300_000]),
            ("balanced", 30_000_000,
             [3_400_000, 4_100_000, 6_875_000, 7_125_000, 7_300_000],
             [240_000] * 5),
            ("balanced", 50_000_000, [9_700_000] * 4 + [10_000_000], [240_000] * 5),
        )
        for profile, target_us, measured_us, padding_us in cases:
            with self.subTest(profile=profile, target_us=target_us), tempfile.TemporaryDirectory() as temp_dir:
                job_dir = make_five_segment_audio_job(Path(temp_dir))
                script_path = job_dir / "scripts/script.json"
                script = json.loads(script_path.read_text())
                script["target_duration"] = target_us / 1_000_000
                for segment in script["segments"]:
                    segment["target_duration"] = target_us / 5_000_000
                script_path.write_text(json.dumps(script))
                settings_path = job_dir / "templates/audio.json"
                settings = json.loads(settings_path.read_text())
                settings["delivery"].update({
                    "target_duration_us": target_us,
                    "pause_profile": profile,
                })
                settings_path.write_text(json.dumps(settings))

                starts_us, cursor_us = [], 0
                for speech_us, pause_us in zip(measured_us, padding_us):
                    starts_us.append(cursor_us)
                    cursor_us += speech_us + pause_us
                words = [
                    {
                        "word": f"word{index}",
                        "start": (start_us + 100_000) / 1_000_000,
                        "end": (start_us + 200_000) / 1_000_000,
                        "score": 0.9,
                    }
                    for index, start_us in enumerate(starts_us)
                ]
                enable_alignment(job_dir)
                prepare_audio(
                    job_dir,
                    runner=alignment_runner(
                        words,
                        runner=real_wav_runner(
                            [], {1.0: [value / 1_000_000 for value in measured_us]},
                        ),
                    ),
                    binary_check=lambda _: None,
                )
                (job_dir / "audio/music_selection.json").write_text(
                    json.dumps({"brief": {}, "rankings": []}),
                )
                build_audio(job_dir)

                state = json.loads((job_dir / "audio/prepared/state.json").read_text())
                timings = json.loads((job_dir / "audio/timings.json").read_text())
                voice_duration_us = round(float(json.loads(subprocess.run(
                    ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                     "-of", "json", str(job_dir / "audio/voice.wav")],
                    check=True, capture_output=True, text=True,
                ).stdout)["format"]["duration"]) * 1_000_000)
                self.assertEqual(state["delivery"]["segment_padding_us"], padding_us)
                self.assertEqual(state["delivery"]["measured_speech_duration_us"], sum(measured_us))
                self.assertEqual(sum(state["delivery"]["slot_durations_us"]), target_us)
                self.assertEqual(state["delivery"]["final_duration_us"], target_us)
                self.assertEqual(timings["duration_us"], target_us)
                self.assertEqual(voice_duration_us, target_us)
                self.assertEqual(
                    target_us - timings["segments"][-1]["end_us"],
                    padding_us[-1],
                )
                self.assertEqual(
                    check_audio(
                        job_dir,
                        level_probe=valid_level_probe,
                    ),
                    [],
                )
                if target_us == 36_500_000:
                    shortened = job_dir / "audio/voice.shortened.wav"
                    subprocess.run([
                        "ffmpeg", "-v", "error", "-y", "-i",
                        str(job_dir / "audio/voice.wav"), "-t", "36",
                        "-c:a", "pcm_s16le", str(shortened),
                    ], check=True, capture_output=True, text=True)
                    shortened.replace(job_dir / "audio/voice.wav")
                    self.assertIn(
                        "adaptive voice duration does not match approved duration",
                        check_audio(job_dir, level_probe=valid_level_probe),
                    )
    def test_check_rejects_prepared_narration_fingerprint_mismatch(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_five_segment_audio_job(Path(temp_dir))
            prepare_adaptive_formal_job(job_dir)
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings["tts"]["voice"] = "af_bella"
            settings_path.write_text(json.dumps(settings))

            errors = check_audio(
                job_dir,
                probe=adaptive_formal_probe,
                level_probe=valid_level_probe,
            )

            self.assertIn("prepared narration fingerprint mismatch", errors)
            (job_dir / "audio/prepared/state.json").write_text("not-json")
            self.assertIn(
                "invalid JSON: audio/prepared/state.json",
                check_audio(
                    job_dir, probe=adaptive_formal_probe,
                    level_probe=valid_level_probe,
                ),
            )

    def test_check_rejects_formal_segment_hash_mismatch(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_five_segment_audio_job(Path(temp_dir))
            prepare_adaptive_formal_job(job_dir)
            (job_dir / "audio/segments/seg_001.wav").write_bytes(b"tampered")

            errors = check_audio(
                job_dir, probe=adaptive_formal_probe,
                level_probe=valid_level_probe,
            )

            self.assertIn("formal segment hash mismatch: seg_001", errors)

    def test_prepare_adaptive_total_uses_dynamic_slots_and_one_global_speed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_five_segment_audio_job(Path(temp_dir))
            calls = []
            result = prepare_audio(
                job_dir,
                runner=duration_sensitive_runner(
                    calls,
                    {1.0: [3.4, 4.1, 6.875, 7.125, 7.3]},
                    voice_duration=30.0,
                ),
                binary_check=lambda _: None,
            )

            state = json.loads((job_dir / "audio/prepared/state.json").read_text())
            timings = json.loads((job_dir / "audio/prepared/timings.json").read_text())
            self.assertFalse(result["cached"])
            self.assertEqual(state["delivery"]["slot_policy"], "adaptive_total")
            self.assertEqual(state["delivery"]["pause_profile"], "balanced")
            self.assertEqual(
                state["delivery"]["slot_durations_us"],
                [3_640_000, 4_340_000, 7_115_000, 7_365_000, 7_540_000],
            )
            self.assertEqual(timings["duration_us"], 30_000_000)
            self.assertEqual(
                [item["start_us"] for item in timings["segments"]],
                [0, 3_640_000, 7_980_000, 15_095_000, 22_460_000],
            )
            speeds = {
                float(command[command.index("--speed") + 1])
                for command in calls
                if "mlx_audio.tts.generate" in command
            }
            self.assertEqual(speeds, {1.0})

    def test_prepare_rejects_adaptive_voice_duration_off_by_49ms(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_five_segment_audio_job(Path(temp_dir))

            with self.assertRaisesRegex(
                RuntimeError, "^prepared voice duration does not match approved duration$",
            ):
                prepare_audio(
                    job_dir,
                    runner=duration_sensitive_runner(
                        [], {1.0: [3.4, 4.1, 6.875, 7.125, 7.3]},
                        voice_duration=29.951,
                    ),
                    binary_check=lambda _: None,
                )

    def test_prepare_rebuilds_when_report_model_is_tampered(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_five_segment_audio_job(Path(temp_dir))
            runner = duration_sensitive_runner(
                [], {1.0: [3.4, 4.1, 6.875, 7.125, 7.3]}, voice_duration=30.0,
            )
            prepare_audio(job_dir, runner=runner, binary_check=lambda _: None)
            state_path = job_dir / "audio/prepared/state.json"
            state = json.loads(state_path.read_text())
            state["model"] = "tampered-model"
            state_path.write_text(json.dumps(state))

            rebuilt = prepare_audio(
                job_dir, runner=runner, binary_check=lambda _: None,
            )

            self.assertFalse(rebuilt["cached"])

    def test_prepare_rebuilds_when_adaptive_reference_fit_is_integer_zero(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_five_segment_audio_job(Path(temp_dir))
            runner = duration_sensitive_runner(
                [], {1.0: [3.4, 4.1, 6.875, 7.125, 7.3]}, voice_duration=30.0,
            )
            prepare_audio(job_dir, runner=runner, binary_check=lambda _: None)
            state_path = job_dir / "audio/prepared/state.json"
            state = json.loads(state_path.read_text())
            self.assertIs(state["delivery"]["reference_fit"], False)
            state["delivery"]["reference_fit"] = 0
            state_path.write_text(json.dumps(state))

            rebuilt = prepare_audio(
                job_dir, runner=runner, binary_check=lambda _: None,
            )

            self.assertFalse(rebuilt["cached"])

    def test_build_blocks_integer_adaptive_reference_fit_and_preserves_gate_warning(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_five_segment_audio_job(Path(temp_dir))
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner(
                    [
                        {"word": "word0", "start": 0.1, "end": 3.3, "score": 0.9},
                        {"word": "word1", "start": 3.7, "end": 7.6, "score": 0.9},
                        {"word": "word2", "start": 8.1, "end": 14.7, "score": 0.9},
                        {"word": "word3", "start": 15.2, "end": 22.1, "score": 0.9},
                        {"word": "word4", "start": 22.6, "end": 29.6, "score": 0.9},
                    ],
                    runner=duration_sensitive_runner(
                        [], {1.0: [3.4, 4.1, 6.875, 7.125, 7.3]},
                        voice_duration=30.0,
                    ),
                ),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []}),
            )
            build_audio(job_dir)
            report_path = job_dir / "audio/audio_report.md"
            before = report_path.read_bytes()
            self.assertIn(b"Gate 4 warning", before)
            state_path = job_dir / "audio/prepared/state.json"
            state = json.loads(state_path.read_text())
            self.assertIs(state["delivery"]["reference_fit"], False)
            state["delivery"]["reference_fit"] = 0
            state_path.write_text(json.dumps(state))

            with self.assertRaisesRegex(
                RuntimeError, "^prepared narration state changed$",
            ):
                build_audio(job_dir)

            self.assertEqual(report_path.read_bytes(), before)

    def test_prepare_adaptive_retries_one_global_speed_and_concats_real_padding(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_five_segment_audio_job(Path(temp_dir))
            calls = []
            evidence = {}
            prepare_audio(
                job_dir,
                runner=duration_sensitive_runner(
                    calls,
                    {
                        1.0: [6.0] * 5,
                        1.0417: [3.4, 4.1, 6.875, 7.125, 7.3],
                    },
                    evidence=evidence,
                ),
                binary_check=lambda _: None,
            )

            state = json.loads((job_dir / "audio/prepared/state.json").read_text())
            timings = json.loads((job_dir / "audio/prepared/timings.json").read_text())
            tts_speeds = [
                float(command[command.index("--speed") + 1])
                for command in calls
                if "mlx_audio.tts.generate" in command
            ]
            padding_calls = [
                command for command in calls
                if command[0] == "ffmpeg" and "anullsrc=r=48000:cl=mono" in command
            ]
            concat_calls = [
                command for command in calls
                if command[0] == "ffmpeg"
                and "-f" in command
                and command[command.index("-f") + 1] == "concat"
            ]

            self.assertEqual(state["delivery"]["attempts"], 2)
            self.assertEqual(set(tts_speeds), {1.0, 1.0417})
            self.assertEqual(tts_speeds.count(1.0), 5)
            self.assertEqual(tts_speeds.count(1.0417), 5)
            self.assertEqual(
                state["delivery"]["segment_padding_us"], [240_000] * 5,
            )
            self.assertEqual(
                state["delivery"]["slot_durations_us"],
                [3_640_000, 4_340_000, 7_115_000, 7_365_000, 7_540_000],
            )
            self.assertEqual(
                [item["start_us"] for item in timings["segments"]],
                [0, 3_640_000, 7_980_000, 15_095_000, 22_460_000],
            )
            self.assertEqual(timings["duration_us"], 30_000_000)
            self.assertEqual(
                [float(command[command.index("-t") + 1]) for command in padding_calls],
                [0.24] * 5,
            )
            self.assertEqual(len(concat_calls), 1)
            self.assertEqual(evidence["padding_durations"], [0.24] * 5)
            self.assertEqual(len(evidence["concat_items"]), 10)

    def test_prepare_adaptive_failure_preserves_previous_prepared_group(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_five_segment_audio_job(Path(temp_dir))
            prepare_audio(
                job_dir,
                runner=duration_sensitive_runner(
                    [],
                    {1.0: [3.4, 4.1, 6.875, 7.125, 7.3]},
                    voice_duration=30.0,
                ),
                binary_check=lambda _: None,
            )
            prepared = job_dir / "audio/prepared"
            before = {
                path.relative_to(prepared): path.read_bytes()
                for path in prepared.rglob("*") if path.is_file()
            }
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings["delivery"]["pause_profile"] = "warm"
            settings_path.write_text(json.dumps(settings))

            with self.assertRaisesRegex(
                ValueError,
                "^adaptive speed correction is outside configured bounds$",
            ):
                prepare_audio(
                    job_dir,
                    runner=duration_sensitive_runner([], {1.0: [7.0] * 5}),
                    binary_check=lambda _: None,
                )

            after = {
                path.relative_to(prepared): path.read_bytes()
                for path in prepared.rglob("*") if path.is_file()
            }
            self.assertEqual(after, before)

    def assert_alignment_blocked(self, words, message, *, raw=False):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            with self.assertRaisesRegex(ValueError, f"^{message}$"):
                prepare_audio(
                    job_dir, runner=alignment_runner(words, raw=raw),
                    binary_check=lambda _: None,
                )
            failures = list((job_dir / "audio/failed_prepares").iterdir())
            self.assertEqual(len(failures), 1)
            self.assertEqual(
                json.loads((failures[0] / "error.json").read_text())["reason"],
                message,
            )

    def test_prepare_reports_missing_aligned_word(self):
        self.assert_alignment_blocked(
            [{"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9}],
            "WhisperX word count does not match approved script",
        )

    def test_prepare_reports_low_aligned_word_confidence(self):
        self.assert_alignment_blocked([
            {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.49},
            {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
        ], "WhisperX word confidence below minimum")

    def test_prepare_reports_extra_aligned_word(self):
        self.assert_alignment_blocked(
            [
                {"word": f"word{index}", "start": index * 0.3, "end": index * 0.3 + 0.2, "score": 0.9}
                for index in range(3)
            ],
            "WhisperX word count does not match approved script",
        )

    def test_prepare_reports_reordered_aligned_word(self):
        self.assert_alignment_blocked([
            {"word": "word1", "start": 0.1, "end": 0.5, "score": 0.9},
            {"word": "word0", "start": 0.6, "end": 1.0, "score": 0.9},
        ], "WhisperX word order does not match approved script")

    def test_prepare_reports_overlapping_aligned_word_time(self):
        self.assert_alignment_blocked([
            {"word": "word0", "start": 0.1, "end": 0.7, "score": 0.9},
            {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
        ], "WhisperX word timings are not monotonic")

    def test_prepare_reports_word_outside_approved_segment(self):
        self.assert_alignment_blocked([
            {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
            {"word": "word1", "start": 0.6, "end": 1.9, "score": 0.9},
        ], "WhisperX word is outside approved segment")

    def test_prepare_reports_malformed_alignment_output(self):
        self.assert_alignment_blocked(
            "not-json", "invalid WhisperX output", raw=True,
        )

    def test_prepare_reports_missing_alignment_output(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            audio_runner = duration_sensitive_runner([], {1.0: 1.1, 0.85: 1.8})

            def runner(command, **kwargs):
                if "--segments-json" in command:
                    return SimpleNamespace(stdout="")
                return audio_runner(command, **kwargs)

            with self.assertRaisesRegex(ValueError, "^invalid WhisperX output$"):
                prepare_audio(job_dir, runner=runner, binary_check=lambda _: None)

    def test_prepare_reports_non_utf8_alignment_output(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            audio_runner = duration_sensitive_runner([], {1.0: 1.1, 0.85: 1.8})

            def runner(command, **kwargs):
                if "--segments-json" in command:
                    Path(command[command.index("--output") + 1]).write_bytes(b"\xff")
                    return SimpleNamespace(stdout="")
                return audio_runner(command, **kwargs)

            with self.assertRaisesRegex(ValueError, "^invalid WhisperX output$"):
                prepare_audio(job_dir, runner=runner, binary_check=lambda _: None)

    def test_prepare_reports_malformed_alignment_word_shape(self):
        self.assert_alignment_blocked([
            {"word": 1, "start": 0.1, "end": 0.5, "score": 0.9},
            {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
        ], "invalid WhisperX word")

    def test_prepare_reports_alignment_command_failure(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)

            def binary_check(name):
                if name == sys.executable:
                    raise RuntimeError("aligner missing")

            with self.assertRaisesRegex(
                RuntimeError, "^WhisperX alignment failed$",
            ):
                prepare_audio(
                    job_dir,
                    runner=duration_sensitive_runner(
                        [], {1.0: 1.1, 0.85: 1.8},
                    ),
                    binary_check=binary_check,
                )
            failures = list((job_dir / "audio/failed_prepares").iterdir())
            self.assertEqual(len(failures), 1)
            self.assertEqual(
                json.loads((failures[0] / "error.json").read_text())["stage"],
                "alignment_command",
            )

    def test_prepare_preserves_failed_alignment_staging_and_old_prepared(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            words = [
                {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
            ]
            runner = alignment_runner(words)
            prepare_audio(job_dir, runner=runner, binary_check=lambda _: None)
            prepared_dir = job_dir / "audio/prepared"
            before = {
                path.relative_to(prepared_dir): path.read_bytes()
                for path in prepared_dir.rglob("*")
                if path.is_file()
            }
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings["alignment"]["min_word_confidence"] = 0.95
            settings_path.write_text(json.dumps(settings))

            with self.assertRaisesRegex(
                ValueError, "^WhisperX word confidence below minimum$",
            ):
                prepare_audio(job_dir, runner=runner, binary_check=lambda _: None)

            self.assertEqual(
                {
                    path.relative_to(prepared_dir): path.read_bytes()
                    for path in prepared_dir.rglob("*")
                    if path.is_file()
                },
                before,
            )
            failures = list((job_dir / "audio/failed_prepares").iterdir())
            self.assertEqual(len(failures), 1)
            error = json.loads((failures[0] / "error.json").read_text())
            self.assertEqual(error["stage"], "alignment_validation")
            self.assertEqual(
                error["reason"], "WhisperX word confidence below minimum",
            )
            self.assertEqual(len(error["fingerprint"]), 64)
            self.assertEqual(len(error["voice_sha256"]), 64)
            self.assertTrue((failures[0] / "voice.wav").is_file())
            self.assertTrue((failures[0] / "timings.json").is_file())
            self.assertFalse((job_dir / "audio/voice.wav").exists())

    def test_prepare_writes_strict_whisperx_word_timings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            script_path = job_dir / "scripts/script.json"
            script = json.loads(script_path.read_text())
            script["segments"][0]["text"] = "First line."
            script_path.write_text(json.dumps(script))
            enable_alignment(job_dir)
            aligned_words = [
                {"word": " First", "start": 0.10, "end": 0.55, "score": 0.97},
                {"word": "line.", "start": 0.60, "end": 1.10, "score": 0.96},
            ]
            runner = duration_sensitive_runner([], {1.0: 1.1, 0.85: 1.8})
            alignment_calls = []

            def aligned_audio_runner(command, **kwargs):
                aligned = mock_alignment(command, aligned_words)
                if aligned:
                    alignment_calls.append(command)
                return aligned or runner(command, **kwargs)

            prepare_audio(
                job_dir, runner=aligned_audio_runner, binary_check=lambda _: None,
            )

            payload = json.loads(
                (job_dir / "audio/prepared/word_timings.json").read_text()
            )
            self.assertEqual(
                set(payload),
                {
                    "version", "method", "formal_export_allowed",
                    "audio_sha256", "script_sha256", "language", "words",
                },
            )
            self.assertEqual(payload["method"], "whisperx")
            self.assertTrue(payload["formal_export_allowed"])
            self.assertEqual(payload["language"], "en")
            self.assertEqual(
                payload["audio_sha256"],
                sha256_file(job_dir / "audio/prepared/voice.wav"),
            )
            self.assertEqual(payload["script_sha256"], sha256_file(script_path))
            self.assertEqual(len(alignment_calls), 1)
            alignment_call = alignment_calls[0]
            audio_input = Path(alignment_call[alignment_call.index("--audio") + 1])
            segments_input = Path(
                alignment_call[alignment_call.index("--segments-json") + 1]
            )
            self.assertEqual(audio_input.name, "voice.wav")
            self.assertEqual(segments_input, audio_input.parent / "timings.json")
            self.assertEqual(
                alignment_call[alignment_call.index("--language") + 1], "en",
            )
            self.assertEqual(
                alignment_call[alignment_call.index("--device") + 1], "cpu",
            )
            self.assertEqual(
                payload["words"],
                [
                    {
                        "word_index": 0,
                        "segment_id": "seg_001",
                        "text": "First",
                        "start_us": 100_000,
                        "end_us": 550_000,
                        "confidence": 0.97,
                        "review_status": "passed",
                        "review_code": None,
                    },
                    {
                        "word_index": 1,
                        "segment_id": "seg_001",
                        "text": "line",
                        "start_us": 600_000,
                        "end_us": 1_100_000,
                        "confidence": 0.96,
                        "review_status": "passed",
                        "review_code": None,
                    },
                ],
            )

    def test_prepare_cache_hashes_and_rebuilds_modified_word_timings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            words = [
                {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
            ]
            runner = alignment_runner(words)

            first = prepare_audio(job_dir, runner=runner, binary_check=lambda _: None)
            state = json.loads((job_dir / "audio/prepared/state.json").read_text())
            word_path = job_dir / "audio/prepared/word_timings.json"

            self.assertFalse(first["cached"])
            self.assertEqual(
                state["prepared_sha256"]["word_timings.json"], sha256_file(word_path),
            )
            self.assertTrue(
                prepare_audio(job_dir, runner=runner, binary_check=lambda _: None)["cached"]
            )

            word_path.write_text("tampered")
            rebuilt = prepare_audio(
                job_dir, runner=runner, binary_check=lambda _: None,
            )

            self.assertFalse(rebuilt["cached"])
            self.assertEqual(
                json.loads(word_path.read_text())["method"], "whisperx",
            )

    def test_prepare_cache_binds_raw_script_file_hash(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            runner = alignment_runner([
                {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
            ])
            first = prepare_audio(
                job_dir, runner=runner, binary_check=lambda _: None,
            )
            script_path = job_dir / "scripts/script.json"
            script = json.loads(script_path.read_text())
            script_path.write_text(
                json.dumps(script, ensure_ascii=False, indent=4, sort_keys=True) + "\n"
            )

            rebuilt = prepare_audio(
                job_dir, runner=runner, binary_check=lambda _: None,
            )

            self.assertFalse(first["cached"])
            self.assertFalse(rebuilt["cached"])
            state = json.loads((job_dir / "audio/prepared/state.json").read_text())
            words = json.loads(
                (job_dir / "audio/prepared/word_timings.json").read_text()
            )
            self.assertEqual(state["script_sha256"], sha256_file(script_path))
            self.assertEqual(words["script_sha256"], sha256_file(script_path))
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )
            build_audio(job_dir)
            self.assertTrue((job_dir / "audio/voice.wav").is_file())

    def test_prepare_rebuilds_missing_word_timings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            runner = alignment_runner([
                {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
            ])
            prepare_audio(job_dir, runner=runner, binary_check=lambda _: None)
            word_path = job_dir / "audio/prepared/word_timings.json"
            word_path.unlink()

            rebuilt = prepare_audio(
                job_dir, runner=runner, binary_check=lambda _: None,
            )

            self.assertFalse(rebuilt["cached"])
            self.assertTrue(word_path.is_file())

    def test_prepare_normalizes_voice_before_alignment(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=20, target_duration=10)
            settings_path = job_dir / "templates" / "audio.json"
            settings = json.loads(settings_path.read_text())
            settings["delivery_reference"] = "explainer_165"
            settings_path.write_text(json.dumps(settings))
            calls = []

            prepare_audio(
                job_dir,
                runner=loudness_runner(calls, output_tp=-1.2),
                binary_check=lambda _: None,
            )

            state = json.loads((job_dir / "audio/prepared/state.json").read_text())
            self.assertAlmostEqual(state["level"]["integrated_lufs"], -16.0)
            self.assertEqual(state["level"]["true_peak_db"], -1.2)
            loudnorm_calls = [
                command for command in calls if "loudnorm" in " ".join(command)
            ]
            self.assertEqual(len(loudnorm_calls), 2)
            self.assertTrue(
                all("TP=-1.2" in " ".join(command) for command in loudnorm_calls)
            )
            self.assertIn("print_format=json", " ".join(loudnorm_calls[0]))
            self.assertIn("measured_I=", " ".join(loudnorm_calls[1]))
            self.assertEqual(
                (job_dir / "audio/prepared/voice.wav").read_bytes(), b"normalized",
            )
            self.assertEqual(
                state["voice_sha256"],
                sha256_file(job_dir / "audio/prepared/voice.wav"),
            )

    def test_prepare_blocks_when_normalized_voice_misses_level_target(self):
        for output_i in (-14.99, -17.01):
            with self.subTest(output_i=output_i), tempfile.TemporaryDirectory() as temp_dir:
                job_dir = make_audio_job(Path(temp_dir), word_count=20, target_duration=10)
                settings_path = job_dir / "templates" / "audio.json"
                settings = json.loads(settings_path.read_text())
                settings["delivery_reference"] = "explainer_165"
                settings_path.write_text(json.dumps(settings))

                with self.assertRaisesRegex(
                    ValueError, "normalized voice loudness is outside target",
                ):
                    prepare_audio(
                        job_dir,
                        runner=loudness_runner([], output_i=output_i),
                        binary_check=lambda _: None,
                    )
                self.assertFalse((job_dir / "audio/prepared/state.json").exists())

    def test_prepare_accepts_normalized_voice_within_one_lufs_target(self):
        for output_i in (-15.5, -16.5, -15.0, -17.0):
            with self.subTest(output_i=output_i), tempfile.TemporaryDirectory() as temp_dir:
                job_dir = make_audio_job(Path(temp_dir), word_count=20, target_duration=10)
                settings_path = job_dir / "templates" / "audio.json"
                settings = json.loads(settings_path.read_text())
                settings["delivery_reference"] = "explainer_165"
                settings_path.write_text(json.dumps(settings))

                prepare_audio(
                    job_dir,
                    runner=loudness_runner([], output_i=output_i),
                    binary_check=lambda _: None,
                )

                state = json.loads(
                    (job_dir / "audio/prepared/state.json").read_text()
                )
                self.assertEqual(state["level"]["integrated_lufs"], output_i)

    def test_prepare_rebuilds_for_each_delivery_fingerprint_change(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime_root = root / "runtime" / "skills" / "tiktok-audio-builder"
            runtime_path = runtime_root / "code" / "audio.py"
            reference_path = runtime_root / "references" / "voice_reference.json"
            schema_path = root / "runtime/schemas/voice-reference.schema.json"
            runtime_path.parent.mkdir(parents=True)
            reference_path.parent.mkdir(parents=True)
            schema_path.parent.mkdir(parents=True)
            runtime_path.write_bytes(
                (ROOT / "skills/tiktok-audio-builder/code/audio.py").read_bytes()
            )
            reference_path.write_bytes(
                (
                    ROOT
                    / "skills/tiktok-audio-builder/references/voice_reference.json"
                ).read_bytes()
            )
            schema_path.write_bytes(
                (ROOT / "schemas/voice-reference.schema.json").read_bytes()
            )
            spec = importlib.util.spec_from_file_location(
                "isolated_audio_builder_runtime", runtime_path
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            cases = (
                ("delivery_reference", {"delivery_reference": "conversion_200"}, False),
                ("speed_min", {"speed_min": 0.9}, False),
                ("speed_max", {"speed_max": 1.1}, False),
                ("voice_reference_sha256", {}, True),
            )
            for name, setting_change, change_reference in cases:
                with self.subTest(name=name):
                    job_dir = make_audio_job(root / name, word_count=75, target_duration=37)
                    settings_path = job_dir / "templates/audio.json"
                    settings = json.loads(settings_path.read_text())
                    settings["delivery_reference"] = "explainer_165"
                    settings_path.write_text(json.dumps(settings))

                    module.prepare_audio(
                        job_dir,
                        runner=fake_audio_runner,
                        binary_check=lambda _: None,
                    )
                    cached = module.prepare_audio(
                        job_dir,
                        runner=fake_audio_runner,
                        binary_check=lambda _: None,
                    )
                    old_fingerprint = cached["fingerprint"]
                    self.assertTrue(cached["cached"])

                    if change_reference:
                        reference_path.write_text(reference_path.read_text() + "\n")
                    else:
                        settings.update(setting_change)
                        settings_path.write_text(json.dumps(settings))
                    rebuilt = module.prepare_audio(
                        job_dir,
                        runner=fake_audio_runner,
                        binary_check=lambda _: None,
                    )
                    state = json.loads(
                        (job_dir / "audio/prepared/state.json").read_text()
                    )

                    self.assertFalse(rebuilt["cached"])
                    self.assertNotEqual(rebuilt["fingerprint"], old_fingerprint)
                    self.assertEqual(state["fingerprint"], rebuilt["fingerprint"])

    def test_narration_fingerprint_includes_alignment_inputs(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            wrapper_path = Path(temp_dir) / "whisperx_align.py"
            wrapper_path.write_bytes(
                (ROOT / "skills/tiktok-audio-builder/code/whisperx_align.py").read_bytes()
            )
            reference_path = (
                ROOT / "skills/tiktok-audio-builder/references/voice_reference.json"
            )
            settings = {
                "tts": {"command": ["tts"], "model": "m", "voice": "v", "language": "en", "speed": 1},
                "delivery_reference": "explainer_165",
                "alignment": {
                    "command": [sys.executable, str(wrapper_path)],
                    "language": "en",
                    "min_word_confidence": 0.5,
                },
            }
            fingerprint = _narration_fingerprint(SCRIPT, settings, reference_path)
            for key, value in (
                ("command", [sys.executable, "-u", str(wrapper_path)]),
                ("language", "es"),
                ("min_word_confidence", 0.6),
            ):
                changed = json.loads(json.dumps(settings))
                changed["alignment"][key] = value
                self.assertNotEqual(
                    _narration_fingerprint(SCRIPT, changed, reference_path),
                    fingerprint,
                )
            wrapper_path.write_text(wrapper_path.read_text() + "\n")
            self.assertNotEqual(
                _narration_fingerprint(SCRIPT, settings, reference_path), fingerprint,
            )

    def test_delivery_policy_defaults_to_fixed_and_validates_adaptive_fields(self):
        script = {"target_duration": 30, "segments": [{} for _ in range(5)]}
        fixed = _delivery_policy(script, {"tts": {}})
        self.assertEqual(fixed["slot_policy"], "fixed")
        self.assertEqual(_delivery_policy(script, {"delivery": None}), fixed)
        adaptive = _delivery_policy(script, {
            "delivery": {
                "slot_policy": "adaptive_total",
                "target_duration_us": 30_000_000,
                "pause_profile": "warm",
            }
        })
        self.assertEqual(
            adaptive["inter_pause_us"], [300_000, 450_000, 300_000, 450_000],
        )
        self.assertEqual(adaptive["target_tail_us"], 300_000)
        for delivery in ([], 0, "adaptive_total", ["adaptive_total"]):
            with self.subTest(delivery=delivery), self.assertRaisesRegex(
                ValueError, "delivery",
            ):
                _delivery_policy(script, {"delivery": delivery})
        for delivery, message in (
            (
                {
                    "slot_policy": "other",
                    "target_duration_us": 30_000_000,
                    "pause_profile": "warm",
                },
                "slot_policy",
            ),
            (
                {
                    "slot_policy": "adaptive_total",
                    "target_duration_us": 29_000_000,
                    "pause_profile": "warm",
                },
                "target_duration_us",
            ),
            (
                {
                    "slot_policy": "adaptive_total",
                    "target_duration_us": 30_000_000,
                    "pause_profile": "other",
                },
                "pause_profile",
            ),
        ):
            with self.subTest(delivery=delivery), self.assertRaisesRegex(ValueError, message):
                _delivery_policy(script, {"delivery": delivery})

    def test_narration_fingerprint_separates_delivery_policies(self):
        reference = ROOT / "skills/tiktok-audio-builder/references/voice_reference.json"
        script = {"target_duration": 30, "segments": [{} for _ in range(5)]}
        base = {
            "tts": {
                "command": ["tts"], "model": "m", "voice": "v",
                "language": "a", "speed": 1,
            },
            "delivery_reference": "explainer_165",
        }
        adaptive = json.loads(json.dumps(base))
        adaptive["delivery"] = {
            "slot_policy": "adaptive_total",
            "target_duration_us": 30_000_000,
            "pause_profile": "balanced",
        }
        changed = json.loads(json.dumps(adaptive))
        changed["delivery"]["pause_profile"] = "crisp"
        self.assertNotEqual(
            _narration_fingerprint(script, base, reference),
            _narration_fingerprint(script, adaptive, reference),
        )
        self.assertNotEqual(
            _narration_fingerprint(script, adaptive, reference),
            _narration_fingerprint(script, changed, reference),
        )

    def test_narration_fingerprint_versions_slot_algorithm_and_ignores_dead_pause(self):
        reference_path = (
            ROOT / "skills/tiktok-audio-builder/references/voice_reference.json"
        )
        settings = {
            "tts": {
                "command": ["tts"], "model": "m", "voice": "v",
                "language": "en", "speed": 1,
            },
            "pause_ms": 120,
            "delivery_reference": "explainer_165",
        }
        fingerprint = _narration_fingerprint(SCRIPT, settings, reference_path)
        changed_pause = json.loads(json.dumps(settings))
        changed_pause["pause_ms"] = 999
        self.assertEqual(
            _narration_fingerprint(SCRIPT, changed_pause, reference_path),
            fingerprint,
        )
        legacy_payload = {
            "script": SCRIPT,
            "tts": settings["tts"],
            "pause_ms": 120,
            "delivery_reference": "explainer_165",
            "voice_reference_sha256": sha256_file(reference_path),
            "speed_min": 0.85,
            "speed_max": 1.2,
            "alignment": None,
        }
        legacy_fingerprint = hashlib.sha256(
            json.dumps(
                legacy_payload, sort_keys=True, ensure_ascii=False,
            ).encode()
        ).hexdigest()
        self.assertNotEqual(fingerprint, legacy_fingerprint)

    def test_prepare_rebuilds_complete_legacy_algorithm_caches(self):
        for legacy_version in ("2", "3", "4"):
            with self.subTest(legacy_version=legacy_version), tempfile.TemporaryDirectory() as temp_dir:
                job_dir = make_audio_job(
                    Path(temp_dir), word_count=4, target_duration=2,
                )
                script_path = job_dir / "scripts/script.json"
                script = json.loads(script_path.read_text())
                script["segments"] = [
                    {
                        "segment_id": f"seg_{index + 1:03d}",
                        "text": f"word{index * 2} word{index * 2 + 1}",
                        "material_category": "Hook",
                        "target_duration": 1.0,
                    }
                    for index in range(2)
                ]
                script_path.write_text(json.dumps(script))
                settings_path = job_dir / "templates/audio.json"
                settings = json.loads(settings_path.read_text())
                settings["delivery_reference"] = "explainer_165"
                settings_path.write_text(json.dumps(settings))
                calls = []
                runner = duration_sensitive_runner(calls, {1.0: 0.9})
                prepare_audio(job_dir, runner=runner, binary_check=lambda _: None)

                reference_path = (
                    ROOT / "skills/tiktok-audio-builder/references/voice_reference.json"
                )
                legacy_payload = {
                    "algorithm_version": legacy_version,
                    "script": script,
                    "script_sha256": sha256_file(script_path),
                    "tts": {
                        key: settings["tts"].get(key)
                        for key in (
                            "command", "model", "voice", "language", "speed",
                        )
                    },
                    "delivery_reference": "explainer_165",
                    "voice_reference_sha256": sha256_file(reference_path),
                    "speed_min": 0.85,
                    "speed_max": 1.2,
                    "alignment": None,
                }
                legacy_fingerprint = hashlib.sha256(
                    json.dumps(
                        legacy_payload, sort_keys=True, ensure_ascii=False,
                    ).encode()
                ).hexdigest()
                prepared_dir = job_dir / "audio/prepared"
                timings_path = prepared_dir / "timings.json"
                state_path = prepared_dir / "state.json"
                state = json.loads(state_path.read_text())
                state["fingerprint"] = legacy_fingerprint
                if legacy_version == "2":
                    timings = json.loads(timings_path.read_text())
                    timings["duration"] = 1.96
                    timings["duration_us"] = 1_960_000
                    timings_path.write_text(json.dumps(timings))
                    state["delivery"]["segment_padding_us"] = [80_000, 80_000]
                    state["delivery"]["final_duration_us"] = 1_960_000
                    state["prepared_sha256"]["timings.json"] = sha256_file(
                        timings_path
                    )
                state_path.write_text(json.dumps(state))
                before_tts_calls = sum(
                    "mlx_audio.tts.generate" in command for command in calls
                )

                rebuilt = prepare_audio(
                    job_dir, runner=runner, binary_check=lambda _: None,
                )

                self.assertFalse(rebuilt["cached"])
                self.assertGreater(
                    sum("mlx_audio.tts.generate" in command for command in calls),
                    before_tts_calls,
                )
                rebuilt_timings = json.loads(timings_path.read_text())
                self.assertEqual(rebuilt_timings["duration_us"], 2_000_000)
                self.assertEqual(
                    json.loads(state_path.read_text())["delivery"][
                        "segment_padding_us"
                    ],
                    [100_000, 100_000],
                )

    def test_prepare_records_script_driven_delivery_target(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=75, target_duration=37)
            settings = json.loads((job_dir / "templates/audio.json").read_text())
            settings["delivery_reference"] = "explainer_165"
            (job_dir / "templates/audio.json").write_text(json.dumps(settings))

            prepare_audio(job_dir, runner=fake_audio_runner, binary_check=lambda _: None)

            state = json.loads((job_dir / "audio/prepared/state.json").read_text())
            self.assertEqual(state["delivery"]["script_word_count"], 75)
            self.assertEqual(state["delivery"]["target_duration_us"], 37_000_000)
            self.assertAlmostEqual(
                state["delivery"]["required_timeline_wpm"], 121.6, places=1
            )
            self.assertEqual(state["delivery"]["reference_wpm_min"], 160)
            self.assertEqual(state["delivery"]["reference_wpm_max"], 170)

    def test_prepare_rejects_voice_reference_that_fails_schema(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job_dir = make_audio_job(root, word_count=2, target_duration=2)
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings["delivery_reference"] = "broken"
            settings_path.write_text(json.dumps(settings))
            reference_path = root / "voice_reference.json"
            reference_path.write_text(json.dumps({
                "version": "1.0",
                "presets": [{"preset_id": "broken"}],
            }))

            with patch(
                "tiktok_remix.audio._voice_reference_path",
                return_value=reference_path,
            ), self.assertRaisesRegex(
                ValueError, "^voice reference does not match schema$",
            ):
                prepare_audio(
                    job_dir,
                    runner=lambda *_args, **_kwargs: self.fail(
                        "media generation must not start"
                    ),
                    binary_check=lambda _: None,
                )

    def test_prepare_rejects_invalid_approved_segment_slots(self):
        for approved_duration, target_durations, message in (
            (3.2, [0, 2.0], "approved segment duration must be positive"),
            (
                3.2, [1.0, 1.0],
                "approved segment durations must exactly match approved duration",
            ),
        ):
            with self.subTest(target_durations=target_durations):
                with tempfile.TemporaryDirectory() as temp_dir:
                    job_dir = make_audio_job(
                        Path(temp_dir), word_count=4,
                        target_duration=approved_duration,
                    )
                    script_path = job_dir / "scripts/script.json"
                    script = json.loads(script_path.read_text())
                    script["segments"] = [
                        {
                            "segment_id": f"seg_{index + 1:03d}",
                            "text": "one two",
                            "material_category": "Hook",
                            "target_duration": target_duration,
                        }
                        for index, target_duration in enumerate(target_durations)
                    ]
                    script_path.write_text(json.dumps(script))
                    settings_path = job_dir / "templates/audio.json"
                    settings = json.loads(settings_path.read_text())
                    settings["delivery_reference"] = "explainer_165"
                    settings_path.write_text(json.dumps(settings))

                    with self.assertRaisesRegex(ValueError, f"^{message}$"):
                        prepare_audio(
                            job_dir,
                            runner=lambda *_args, **_kwargs: self.fail(
                                "media generation must not start"
                            ),
                            binary_check=lambda _: None,
                        )

    def test_prepare_corrects_speed_at_most_twice_for_script_duration(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=75, target_duration=37)
            settings_path = job_dir / "templates" / "audio.json"
            settings = json.loads(settings_path.read_text())
            settings.update({
                "delivery_reference": "explainer_165",
                "speed_min": 0.95,
                "speed_max": 1.20,
            })
            settings["tts"]["speed"] = 1.12
            settings_path.write_text(json.dumps(settings))
            calls = []

            prepare_audio(
                job_dir,
                runner=duration_sensitive_runner(
                    calls, {1.12: 29.65, 0.95: 34.90},
                ),
                binary_check=lambda _: None,
            )

            state = json.loads((job_dir / "audio/prepared/state.json").read_text())
            timings = json.loads((job_dir / "audio/prepared/timings.json").read_text())
            self.assertLessEqual(state["delivery"]["attempts"], 3)
            self.assertAlmostEqual(state["delivery"]["resolved_speed"], 0.95, places=2)
            self.assertEqual(state["delivery"]["resolved_pause_us"], 0)
            self.assertEqual(state["delivery"]["resolved_tail_us"], 2_100_000)
            self.assertEqual(state["delivery"]["final_duration_us"], 37_000_000)
            self.assertEqual(timings["duration_us"], 37_000_000)
            self.assertLessEqual(
                abs(state["delivery"]["final_duration_us"] - 37_000_000), 50_000,
            )

    def test_prepare_fits_each_approved_slot_and_preserves_fixed_starts(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=6, target_duration=3)
            script_path = job_dir / "scripts/script.json"
            script = json.loads(script_path.read_text())
            script["segments"] = [
                {
                    "segment_id": f"seg_{index + 1:03d}",
                    "text": f"word{index * 2} word{index * 2 + 1}",
                    "material_category": "Hook",
                    "target_duration": 1.0,
                }
                for index in range(3)
            ]
            script_path.write_text(json.dumps(script))
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings.update({
                "delivery_reference": "explainer_165",
                "speed_max": 1.4,
            })
            settings_path.write_text(json.dumps(settings))

            prepare_audio(
                job_dir,
                runner=duration_sensitive_runner(
                    [],
                    {
                        1.0: [0.7, 1.2, 0.6],
                        0.85: [0.82, 1.4, 0.7],
                        1.2: [0.58, 1.0, 0.5],
                    },
                ),
                binary_check=lambda _: None,
            )

            state = json.loads((job_dir / "audio/prepared/state.json").read_text())
            timings = json.loads(
                (job_dir / "audio/prepared/timings.json").read_text()
            )
            self.assertEqual(state["delivery"]["attempts"], 2)
            self.assertEqual(state["delivery"]["resolved_speed"], 1.2)
            self.assertEqual(
                state["delivery"]["segment_padding_us"],
                [420_000, 0, 500_000],
            )
            self.assertEqual(
                [item["start_us"] for item in timings["segments"]],
                [0, 1_000_000, 2_000_000],
            )
            self.assertEqual(
                [item["end_us"] for item in timings["segments"]],
                [580_000, 2_000_000, 2_500_000],
            )
            self.assertEqual(timings["duration_us"], 3_000_000)

    def test_prepare_rejects_any_approved_slot_metadata_difference(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=4, target_duration=2)
            script_path = job_dir / "scripts/script.json"
            script = json.loads(script_path.read_text())
            script["segments"] = [
                {
                    "segment_id": f"seg_{index + 1:03d}",
                    "text": f"word{index * 2} word{index * 2 + 1}",
                    "material_category": "Hook",
                    "target_duration": 0.98,
                }
                for index in range(2)
            ]
            script_path.write_text(json.dumps(script))
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings["delivery_reference"] = "explainer_165"
            settings_path.write_text(json.dumps(settings))

            with self.assertRaisesRegex(
                ValueError,
                "^approved segment durations must exactly match approved duration$",
            ):
                prepare_audio(
                    job_dir,
                    runner=lambda *_args, **_kwargs: self.fail(
                        "media generation must not start"
                    ),
                    binary_check=lambda _: None,
                )

    def test_prepare_blocks_when_final_attempt_still_exceeds_a_segment_slot(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=4, target_duration=2)
            script_path = job_dir / "scripts/script.json"
            script = json.loads(script_path.read_text())
            script["segments"] = [
                {
                    "segment_id": f"seg_{index + 1:03d}",
                    "text": "one two",
                    "material_category": "Hook",
                    "target_duration": 1.0,
                }
                for index in range(2)
            ]
            script_path.write_text(json.dumps(script))
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings.update({
                "delivery_reference": "explainer_165",
                "speed_max": 1.2,
            })
            settings_path.write_text(json.dumps(settings))

            with self.assertRaisesRegex(
                ValueError,
                "^narration exceeds approved segment slot after 2 speed corrections$",
            ):
                prepare_audio(
                    job_dir,
                    runner=duration_sensitive_runner(
                        [],
                        {
                            1.0: [0.9, 1.1],
                            1.1: [0.8, 1.02],
                            1.122: [0.8, 1.001],
                        },
                    ),
                    binary_check=lambda _: None,
                )
            self.assertFalse((job_dir / "audio/prepared").exists())

    def test_prepare_resolves_dynamic_pause_between_segments(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=4, target_duration=37)
            script_path = job_dir / "scripts" / "script.json"
            script = json.loads(script_path.read_text())
            script["segments"] = [
                {"segment_id": "seg_001", "text": "one two", "material_category": "Hook", "target_duration": 18.5},
                {"segment_id": "seg_002", "text": "three four", "material_category": "Demo", "target_duration": 18.5},
            ]
            script_path.write_text(json.dumps(script))
            settings_path = job_dir / "templates" / "audio.json"
            settings = json.loads(settings_path.read_text())
            settings["delivery_reference"] = "explainer_165"
            settings_path.write_text(json.dumps(settings))

            prepare_audio(
                job_dir,
                runner=duration_sensitive_runner([], {1.0: 18.4}),
                binary_check=lambda _: None,
            )

            state = json.loads((job_dir / "audio/prepared/state.json").read_text())
            timings = json.loads((job_dir / "audio/prepared/timings.json").read_text())
            self.assertEqual(state["delivery"]["resolved_pause_us"], 100_000)
            self.assertEqual(state["delivery"]["resolved_tail_us"], 100_000)
            self.assertEqual(timings["segments"][1]["start_us"], 18_500_000)
            self.assertEqual(timings["duration_us"], 37_000_000)

    def test_prepare_prioritizes_approved_duration_over_reference_pause(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=4, target_duration=0.4)
            script_path = job_dir / "scripts" / "script.json"
            script = json.loads(script_path.read_text())
            script["segments"] = [
                {"segment_id": "seg_001", "text": "one two", "material_category": "Hook", "target_duration": 0.2},
                {"segment_id": "seg_002", "text": "three four", "material_category": "Demo", "target_duration": 0.2},
            ]
            script_path.write_text(json.dumps(script))
            settings_path = job_dir / "templates" / "audio.json"
            settings = json.loads(settings_path.read_text())
            settings.update({
                "delivery_reference": "explainer_165",
                "speed_min": 0.5,
                "speed_max": 2.0,
            })
            settings_path.write_text(json.dumps(settings))

            prepare_audio(
                job_dir,
                runner=duration_sensitive_runner([], {1.0: 0.15}),
                binary_check=lambda _: None,
            )

            state = json.loads((job_dir / "audio/prepared/state.json").read_text())
            self.assertEqual(state["delivery"]["attempts"], 1)
            self.assertEqual(state["delivery"]["resolved_pause_us"], 50_000)
            self.assertEqual(state["delivery"]["resolved_tail_us"], 50_000)
            self.assertEqual(state["delivery"]["final_duration_us"], 400_000)
            self.assertFalse(state["delivery"]["reference_fit"])

    def test_build_uses_prepared_dynamic_pause_instead_of_legacy_template_pause(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=4, target_duration=37)
            script_path = job_dir / "scripts" / "script.json"
            script = json.loads(script_path.read_text())
            script["segments"] = [
                {"segment_id": "seg_001", "text": "one two", "material_category": "Hook", "target_duration": 18.5},
                {"segment_id": "seg_002", "text": "three four", "material_category": "Demo", "target_duration": 18.5},
            ]
            script_path.write_text(json.dumps(script))
            settings_path = job_dir / "templates" / "audio.json"
            settings = json.loads(settings_path.read_text())
            settings["delivery_reference"] = "explainer_165"
            settings_path.write_text(json.dumps(settings))
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner(
                    [
                        {"word": "one", "start": 0.1, "end": 0.5, "score": 0.9},
                        {"word": "two", "start": 0.6, "end": 1.0, "score": 0.9},
                        {"word": "three", "start": 18.7, "end": 19.1, "score": 0.9},
                        {"word": "four", "start": 19.2, "end": 19.6, "score": 0.9},
                    ],
                    runner=duration_sensitive_runner([], {1.0: 18.4}),
                ),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )

            build_audio(job_dir)

            timings = json.loads((job_dir / "audio/timings.json").read_text())
            self.assertEqual(timings["segments"][1]["start_us"], 18_500_000)
            self.assertEqual(timings["duration_us"], 37_000_000)

    def test_build_publishes_exact_prepared_segment_timings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=4, target_duration=2)
            script_path = job_dir / "scripts/script.json"
            script = json.loads(script_path.read_text())
            script["segments"] = [
                {
                    "segment_id": f"seg_{index + 1:03d}",
                    "text": f"word{index * 2} word{index * 2 + 1}",
                    "material_category": "Hook",
                    "target_duration": 1.0,
                }
                for index in range(2)
            ]
            script_path.write_text(json.dumps(script))
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner(
                    [
                        {"word": "word0", "start": 0.1, "end": 0.3, "score": 0.9},
                        {"word": "word1", "start": 0.4, "end": 0.7, "score": 0.9},
                        {"word": "word2", "start": 1.1, "end": 1.3, "score": 0.9},
                        {"word": "word3", "start": 1.4, "end": 1.7, "score": 0.9},
                    ],
                    runner=duration_sensitive_runner([], {1.0: 0.8}),
                ),
                binary_check=lambda _: None,
            )
            prepared_timings = (job_dir / "audio/prepared/timings.json").read_bytes()
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )

            build_audio(job_dir)

            self.assertEqual(
                (job_dir / "audio/timings.json").read_bytes(), prepared_timings,
            )

    def test_build_warns_gate_four_when_delivery_misses_reference(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=4, target_duration=0.4)
            script_path = job_dir / "scripts/script.json"
            script = json.loads(script_path.read_text())
            script["segments"] = [
                {
                    "segment_id": f"seg_{index + 1:03d}",
                    "text": f"word{index * 2} word{index * 2 + 1}",
                    "material_category": "Hook",
                    "target_duration": 0.2,
                }
                for index in range(2)
            ]
            script_path.write_text(json.dumps(script))
            settings = enable_alignment(job_dir)
            settings.update({"speed_min": 0.5, "speed_max": 2.0})
            (job_dir / "templates/audio.json").write_text(json.dumps(settings))
            prepare_audio(
                job_dir,
                runner=alignment_runner(
                    [
                        {"word": "word0", "start": 0.01, "end": 0.05, "score": 0.9},
                        {"word": "word1", "start": 0.06, "end": 0.12, "score": 0.9},
                        {"word": "word2", "start": 0.21, "end": 0.25, "score": 0.9},
                        {"word": "word3", "start": 0.26, "end": 0.32, "score": 0.9},
                    ],
                    runner=duration_sensitive_runner([], {1.0: 0.15}),
                ),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )

            build_audio(job_dir)

            self.assertIn(
                "Gate 4 warning: delivery falls outside the selected reference",
                (job_dir / "audio/audio_report.md").read_text(),
            )

    def test_build_blocks_formal_publish_without_alignment(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings["delivery_reference"] = "explainer_165"
            settings_path.write_text(json.dumps(settings))
            prepare_audio(
                job_dir,
                runner=duration_sensitive_runner([], {1.0: 1.1, 0.85: 1.8}),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )

            with self.assertRaisesRegex(
                ValueError, "^formal word timings require WhisperX alignment$",
            ):
                build_audio(job_dir)

            self.assertFalse((job_dir / "audio/voice.wav").exists())

    def test_build_atomically_publishes_verified_word_timings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner([
                    {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                    {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
                ]),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )

            build_audio(job_dir)

            prepared = (job_dir / "audio/prepared/word_timings.json").read_bytes()
            self.assertEqual(
                (job_dir / "audio/word_timings.json").read_bytes(), prepared,
            )
            report = (job_dir / "audio/audio_report.md").read_text()
            for evidence in (
                "method=whisperx", "Word count: 2", "Minimum confidence: 0.9",
                "formal_export_allowed=true",
                f"Audio SHA-256: {sha256_file(job_dir / 'audio/voice.wav')}",
            ):
                self.assertIn(evidence, report)

    def test_build_validates_words_against_staging_timings_before_publish(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner([
                    {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                    {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
                ]),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )
            build_audio(job_dir)
            formal_before = {
                path.relative_to(job_dir / "audio"): path.read_bytes()
                for name in (
                    "voice.wav", "segments", "timings.json", "word_timings.json",
                    "captions.srt", "music_plan.json", "audio_report.md",
                )
                for path in (
                    (job_dir / "audio" / name).rglob("*")
                    if (job_dir / "audio" / name).is_dir()
                    else [job_dir / "audio" / name]
                )
                if path.is_file()
            }
            prepared = job_dir / "audio/prepared"
            timings = json.loads((prepared / "timings.json").read_text())
            timings["segments"][0]["end_us"] = 2_000_000
            (prepared / "timings.json").write_text(json.dumps(timings))
            words = json.loads((prepared / "word_timings.json").read_text())
            words["words"][1]["end_us"] = 2_100_000
            word_path = prepared / "word_timings.json"
            word_path.write_text(json.dumps(words))
            state_path = prepared / "state.json"
            state = json.loads(state_path.read_text())
            state["prepared_sha256"]["timings.json"] = sha256_file(
                prepared / "timings.json"
            )
            state["prepared_sha256"]["word_timings.json"] = sha256_file(word_path)
            state_path.write_text(json.dumps(state))

            with self.assertRaisesRegex(
                ValueError, "^word timing outside approved segment$",
            ):
                build_audio(job_dir)

            self.assertEqual(
                {
                    path.relative_to(job_dir / "audio"): path.read_bytes()
                    for name in (
                        "voice.wav", "segments", "timings.json", "word_timings.json",
                        "captions.srt", "music_plan.json", "audio_report.md",
                    )
                    for path in (
                        (job_dir / "audio" / name).rglob("*")
                        if (job_dir / "audio" / name).is_dir()
                        else [job_dir / "audio" / name]
                    )
                    if path.is_file()
                },
                formal_before,
            )

    def test_build_reports_missing_prepared_word_timings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner([
                    {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                    {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
                ]),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )
            (job_dir / "audio/prepared/word_timings.json").unlink()

            with self.assertRaisesRegex(
                RuntimeError,
                "^prepared narration changed: word_timings.json$",
            ):
                build_audio(job_dir)

    def test_build_reports_malformed_prepared_word_timings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner([
                    {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                    {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
                ]),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )
            word_path = job_dir / "audio/prepared/word_timings.json"
            word_path.write_text("not-json")
            state_path = job_dir / "audio/prepared/state.json"
            state = json.loads(state_path.read_text())
            state["prepared_sha256"]["word_timings.json"] = sha256_file(word_path)
            state_path.write_text(json.dumps(state))

            with self.assertRaisesRegex(ValueError, "^invalid formal word timings$"):
                build_audio(job_dir)

    def test_check_gathers_formal_word_timing_errors_in_validation_order(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner([
                    {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                    {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
                ]),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )
            build_audio(job_dir)
            path = job_dir / "audio/word_timings.json"
            document = json.loads(path.read_text())
            document["words"] = [
                {
                    "word_index": 1, "segment_id": "seg_001", "text": "word1",
                    "start_us": 600_000, "end_us": 1_000_000,
                    "confidence": 0.5,
                    "review_status": "passed", "review_code": None,
                },
                {
                    "word_index": 0, "segment_id": "seg_001", "text": "word0",
                    "start_us": 100_000, "end_us": 1_900_000,
                    "confidence": 0.9,
                    "review_status": "passed", "review_code": None,
                },
            ]
            document["audio_sha256"] = "0" * 64
            document["script_sha256"] = "1" * 64
            path.write_text(json.dumps(document))
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings["alignment"]["min_word_confidence"] = 0.6
            settings_path.write_text(json.dumps(settings))

            errors = check_audio(
                job_dir, probe=lambda _: 2.0, level_probe=valid_level_probe,
            )

            expected = [
                "word timing text/order does not match approved script",
                "word timing indices are not continuous",
                "word timing confidence below minimum",
                "word timings are not monotonic",
                "word timing outside approved segment",
                "word timings audio hash mismatch",
                "word timings script hash mismatch",
            ]
            self.assertEqual(
                [error for error in errors if error in expected], expected,
            )

    def test_check_reports_missing_minimum_confidence_and_continues(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner([
                    {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                    {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
                ]),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )
            build_audio(job_dir)
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings["alignment"].pop("min_word_confidence")
            settings_path.write_text(json.dumps(settings))
            (job_dir / "audio/captions.srt").write_text("wrong\n")

            errors = check_audio(
                job_dir, probe=lambda _: 2.0, level_probe=valid_level_probe,
            )

            self.assertIn("alignment.min_word_confidence is invalid", errors)
            self.assertIn("captions do not match timings", errors)

    def test_prepare_rejects_minimum_confidence_below_formal_floor(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            settings = enable_alignment(job_dir)
            settings["alignment"]["min_word_confidence"] = 0.1
            (job_dir / "templates/audio.json").write_text(json.dumps(settings))

            with self.assertRaisesRegex(
                ValueError, "^alignment.min_word_confidence is invalid$",
            ):
                prepare_audio(
                    job_dir,
                    runner=alignment_runner([
                        {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.1},
                        {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.1},
                    ]),
                    binary_check=lambda _: None,
                )

    def test_build_rejects_minimum_confidence_below_formal_floor(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner([
                    {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                    {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
                ]),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings["alignment"]["min_word_confidence"] = 0.1
            settings_path.write_text(json.dumps(settings))

            with self.assertRaisesRegex(
                ValueError, "^alignment.min_word_confidence is invalid$",
            ):
                build_audio(job_dir)

    def test_check_rejects_low_confidence_config_and_words(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner([
                    {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                    {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
                ]),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )
            build_audio(job_dir)
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings["alignment"]["min_word_confidence"] = 0.1
            settings_path.write_text(json.dumps(settings))
            word_path = job_dir / "audio/word_timings.json"
            words = json.loads(word_path.read_text())
            for word in words["words"]:
                word["confidence"] = 0.1
            word_path.write_text(json.dumps(words))

            errors = check_audio(
                job_dir, probe=lambda _: 2.0, level_probe=valid_level_probe,
            )

            self.assertIn("alignment.min_word_confidence is invalid", errors)
            self.assertIn("word timing confidence below minimum", errors)

    def test_check_reports_malformed_formal_word_timings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner([
                    {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                    {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
                ]),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )
            build_audio(job_dir)
            (job_dir / "audio/word_timings.json").write_text("not-json")

            self.assertIn(
                "invalid formal word timings",
                check_audio(
                    job_dir, probe=lambda _: 2.0,
                    level_probe=valid_level_probe,
                ),
            )

    def test_check_aggregates_each_invalid_json_input(self):
        cases = (
            ("scripts/script.json", "invalid JSON: scripts/script.json"),
            ("audio/timings.json", "invalid JSON: audio/timings.json"),
            ("audio/music_plan.json", "invalid JSON: audio/music_plan.json"),
            ("templates/audio.json", "invalid JSON: templates/audio.json"),
        )
        for relative_path, expected_error in cases:
            with self.subTest(path=relative_path), tempfile.TemporaryDirectory() as temp_dir:
                job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
                enable_alignment(job_dir)
                prepare_audio(
                    job_dir,
                    runner=alignment_runner([
                        {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                        {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
                    ]),
                    binary_check=lambda _: None,
                )
                (job_dir / "audio/music_selection.json").write_text(
                    json.dumps({"brief": {}, "rankings": []})
                )
                build_audio(job_dir)
                (job_dir / relative_path).write_text("not-json")

                errors = check_audio(
                    job_dir,
                    probe=lambda _: 2.0,
                    level_probe=lambda _: {
                        "integrated_lufs": -20.0, "true_peak_db": 0.0,
                    },
                )

                self.assertIn(expected_error, errors)
                self.assertIn("voice loudness outside target", errors)

    def test_check_aggregates_malformed_alignment_object(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner([
                    {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                    {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
                ]),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []}),
            )
            build_audio(job_dir)
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings["alignment"] = "not-an-object"
            settings_path.write_text(json.dumps(settings))

            errors = check_audio(
                job_dir,
                probe=lambda _: 2.0,
                level_probe=lambda _: {
                    "integrated_lufs": -20.0, "true_peak_db": 0.0,
                },
            )

            self.assertIn("alignment must be an object", errors)
            self.assertIn("voice loudness outside target", errors)

    def test_check_aggregates_missing_or_nonlist_script_segments(self):
        for replacement in (None, "not-a-list"):
            with self.subTest(replacement=replacement), tempfile.TemporaryDirectory() as temp_dir:
                job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
                enable_alignment(job_dir)
                prepare_audio(
                    job_dir,
                    runner=alignment_runner([
                        {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                        {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
                    ]),
                    binary_check=lambda _: None,
                )
                (job_dir / "audio/music_selection.json").write_text(
                    json.dumps({"brief": {}, "rankings": []}),
                )
                build_audio(job_dir)
                script_path = job_dir / "scripts/script.json"
                script = json.loads(script_path.read_text())
                if replacement is None:
                    script.pop("segments")
                else:
                    script["segments"] = replacement
                script_path.write_text(json.dumps(script))

                errors = check_audio(
                    job_dir,
                    probe=lambda _: 2.0,
                    level_probe=lambda _: {
                        "integrated_lufs": -20.0, "true_peak_db": 0.0,
                    },
                )

                self.assertIn("script segments must be a list", errors)
                self.assertIn("voice loudness outside target", errors)

    def test_check_aggregates_invalid_adaptive_timing_structure(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_five_segment_audio_job(Path(temp_dir))
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner(
                    [
                        {"word": "word0", "start": 0.1, "end": 3.3, "score": 0.9},
                        {"word": "word1", "start": 3.7, "end": 7.6, "score": 0.9},
                        {"word": "word2", "start": 8.1, "end": 14.7, "score": 0.9},
                        {"word": "word3", "start": 15.2, "end": 22.1, "score": 0.9},
                        {"word": "word4", "start": 22.6, "end": 29.6, "score": 0.9},
                    ],
                    runner=duration_sensitive_runner(
                        [], {1.0: [3.4, 4.1, 6.875, 7.125, 7.3]},
                        voice_duration=30.0,
                    ),
                ),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []}),
            )
            build_audio(job_dir)
            timings_path = job_dir / "audio/timings.json"
            baseline = json.loads(timings_path.read_text())
            durations = {
                "seg_001.wav": 3.4,
                "seg_002.wav": 4.1,
                "seg_003.wav": 6.875,
                "seg_004.wav": 7.125,
                "seg_005.wav": 7.3,
            }
            cases = (
                (
                    "extra segment",
                    lambda timings: timings["segments"].append(
                        dict(timings["segments"][-1]),
                    ),
                    "timing segment count does not match delivery policy",
                ),
                (
                    "non-object segment",
                    lambda timings: timings["segments"].__setitem__(1, "bad"),
                    "timing segment is not an object: 2",
                ),
                (
                    "string end_us",
                    lambda timings: timings["segments"][1].__setitem__("end_us", "bad"),
                    "timing end_us is invalid: seg_002",
                ),
                (
                    "boolean start",
                    lambda timings: timings["segments"][1].__setitem__("start", True),
                    "invalid timing seconds: seg_002",
                ),
                (
                    "non-finite end",
                    lambda timings: timings["segments"][1].__setitem__("end", float("nan")),
                    "invalid timing seconds: seg_002",
                ),
                (
                    "string duration fields",
                    lambda timings: timings.update({"duration_us": "bad", "duration": "bad"}),
                    "timing duration is invalid",
                ),
            )
            for label, mutate, expected_error in cases:
                with self.subTest(label=label):
                    timings = json.loads(json.dumps(baseline))
                    mutate(timings)
                    timings_path.write_text(json.dumps(timings))

                    errors = check_audio(
                        job_dir,
                        probe=lambda path: 30.0 if path.name == "voice.wav" else durations[path.name],
                        level_probe=lambda _: {
                            "integrated_lufs": -20.0,
                            "true_peak_db": 0.0,
                        },
                    )

                    self.assertIn(expected_error, errors)
                    self.assertIn("voice loudness outside target", errors)

    def test_check_aggregates_non_object_script_segment(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_five_segment_audio_job(Path(temp_dir))
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner(
                    [
                        {"word": "word0", "start": 0.1, "end": 3.3, "score": 0.9},
                        {"word": "word1", "start": 3.7, "end": 7.6, "score": 0.9},
                        {"word": "word2", "start": 8.1, "end": 14.7, "score": 0.9},
                        {"word": "word3", "start": 15.2, "end": 22.1, "score": 0.9},
                        {"word": "word4", "start": 22.6, "end": 29.6, "score": 0.9},
                    ],
                    runner=duration_sensitive_runner(
                        [], {1.0: [3.4, 4.1, 6.875, 7.125, 7.3]},
                        voice_duration=30.0,
                    ),
                ),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []}),
            )
            build_audio(job_dir)
            script_path = job_dir / "scripts/script.json"
            baseline = json.loads(script_path.read_text())
            durations = {
                "seg_001.wav": 3.4,
                "seg_002.wav": 4.1,
                "seg_003.wav": 6.875,
                "seg_004.wav": 7.125,
                "seg_005.wav": 7.3,
            }

            cases = (
                (
                    "non-object",
                    lambda script: script["segments"].__setitem__(1, "bad"),
                    "script segment must be an object: 2",
                ),
                (
                    "missing segment id",
                    lambda script: script["segments"][1].pop("segment_id"),
                    "script segment missing segment_id: 2",
                ),
            )
            for label, mutate, expected_error in cases:
                with self.subTest(label=label):
                    script = json.loads(json.dumps(baseline))
                    mutate(script)
                    script_path.write_text(json.dumps(script))

                    errors = check_audio(
                        job_dir,
                        probe=lambda path: 30.0 if path.name == "voice.wav" else durations[path.name],
                        level_probe=lambda _: {
                            "integrated_lufs": -20.0,
                            "true_peak_db": 0.0,
                        },
                    )

                    self.assertIn(expected_error, errors)
                    self.assertIn("voice loudness outside target", errors)

    def test_check_aggregates_invalid_allowed_licenses(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=2)
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner([
                    {"word": "word0", "start": 0.1, "end": 0.5, "score": 0.9},
                    {"word": "word1", "start": 0.6, "end": 1.0, "score": 0.9},
                ]),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []}),
            )
            build_audio(job_dir)
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings["allowed_licenses"] = 0
            settings_path.write_text(json.dumps(settings))

            errors = check_audio(
                job_dir,
                probe=lambda _: 2.0,
                level_probe=lambda _: {
                    "integrated_lufs": -20.0,
                    "true_peak_db": 0.0,
                },
            )

            self.assertIn("allowed_licenses is invalid", errors)
            self.assertIn("voice loudness outside target", errors)

    def test_check_independently_aggregates_formal_media_errors(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=4, target_duration=2)
            script_path = job_dir / "scripts/script.json"
            script = json.loads(script_path.read_text())
            script["segments"] = [
                {
                    "segment_id": f"seg_{index + 1:03d}",
                    "text": f"word{index * 2} word{index * 2 + 1}",
                    "material_category": "Hook",
                    "target_duration": 1.0,
                }
                for index in range(2)
            ]
            script_path.write_text(json.dumps(script))
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner(
                    [
                        {"word": "word0", "start": 0.1, "end": 0.3, "score": 0.9},
                        {"word": "word1", "start": 0.4, "end": 0.7, "score": 0.9},
                        {"word": "word2", "start": 1.1, "end": 1.3, "score": 0.9},
                        {"word": "word3", "start": 1.4, "end": 1.7, "score": 0.9},
                    ],
                    runner=duration_sensitive_runner([], {1.0: 0.8}),
                ),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )
            build_audio(job_dir)
            (job_dir / "audio/segments/seg_002.wav").unlink()
            timings_path = job_dir / "audio/timings.json"
            timings = json.loads(timings_path.read_text())
            timings["duration"] = 1.96
            timings["duration_us"] = 1_960_000
            timings_path.write_text(json.dumps(timings))

            errors = check_audio(
                job_dir,
                probe=lambda path: (
                    2.1 if path.name == "voice.wav"
                    else 0.7 if path.name == "seg_001.wav"
                    else 1.0
                ),
                level_probe=lambda _: {
                    "integrated_lufs": -20.0, "true_peak_db": 0.0,
                },
            )

            for message in (
                "missing audio segment: seg_002.wav",
                "segment duration does not match timing: seg_001",
                "voice duration does not match approved duration",
                "timings duration does not match approved duration",
                "voice loudness outside target",
                "voice true peak exceeds target",
            ):
                self.assertIn(message, errors)

            def failed_level_probe(_):
                raise ValueError("unreadable")

            self.assertIn(
                "voice loudness analysis failed",
                check_audio(
                    job_dir, probe=lambda _: 2.0,
                    level_probe=failed_level_probe,
                ),
            )

    def test_check_reports_timing_shifted_outside_approved_slot_boundary(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=4, target_duration=2)
            script_path = job_dir / "scripts/script.json"
            script = json.loads(script_path.read_text())
            script["segments"] = [
                {
                    "segment_id": f"seg_{index + 1:03d}",
                    "text": f"word{index * 2} word{index * 2 + 1}",
                    "material_category": "Hook",
                    "target_duration": 1.0,
                }
                for index in range(2)
            ]
            script_path.write_text(json.dumps(script))
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner(
                    [
                        {"word": "word0", "start": 0.1, "end": 0.3, "score": 0.9},
                        {"word": "word1", "start": 0.4, "end": 0.7, "score": 0.9},
                        {"word": "word2", "start": 1.1, "end": 1.3, "score": 0.9},
                        {"word": "word3", "start": 1.4, "end": 1.7, "score": 0.9},
                    ],
                    runner=duration_sensitive_runner([], {1.0: 0.8}),
                ),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )
            build_audio(job_dir)
            timings_path = job_dir / "audio/timings.json"
            timings = json.loads(timings_path.read_text())
            second = timings["segments"][1]
            second.update({
                "start_us": 1_100_000,
                "end_us": 1_900_000,
                "duration_us": 800_000,
                "start": 1.1,
                "end": 1.9,
            })
            timings_path.write_text(json.dumps(timings))
            (job_dir / "audio/captions.srt").write_text(render_srt(timings["segments"]))
            word_path = job_dir / "audio/word_timings.json"
            words = json.loads(word_path.read_text())
            for word in words["words"][2:]:
                word["start_us"] += 100_000
                word["end_us"] += 100_000
            word_path.write_text(json.dumps(words))

            self.assertIn(
                "timing start does not match approved slot: seg_002",
                check_audio(
                    job_dir,
                    probe=lambda path: 2.0 if path.name == "voice.wav" else 0.8,
                    level_probe=valid_level_probe,
                ),
            )

    def test_prepare_blocks_when_duration_needs_speed_outside_bounds(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=75, target_duration=37)
            settings_path = job_dir / "templates" / "audio.json"
            settings = json.loads(settings_path.read_text())
            settings.update({"delivery_reference": "explainer_165", "speed_max": 1.20})
            settings_path.write_text(json.dumps(settings))

            with self.assertRaisesRegex(ValueError, "speed correction exceeds configured bounds"):
                prepare_audio(
                    job_dir,
                    runner=duration_sensitive_runner([], {1.0: 50.0}),
                    binary_check=lambda _: None,
                )
            self.assertFalse((job_dir / "audio/prepared/word_timings.json").exists())

    def test_prepare_blocks_when_rendered_voice_does_not_match_timings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=2, target_duration=3)
            settings_path = job_dir / "templates" / "audio.json"
            settings = json.loads(settings_path.read_text())
            settings["delivery_reference"] = "explainer_165"
            settings_path.write_text(json.dumps(settings))

            with self.assertRaisesRegex(RuntimeError, "prepared voice duration does not match timings"):
                prepare_audio(
                    job_dir,
                    runner=duration_sensitive_runner(
                        [], {1.0: 1.0, 0.85: 1.0}, voice_duration=1.0,
                    ),
                    binary_check=lambda _: None,
                )

    def test_check_reports_invalid_music_plans(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = Path(temp_dir)
            for name in ("audio", "scripts", "templates"):
                (job_dir / name).mkdir()
            segments = [
                {
                    "segment_id": "seg_001",
                    "start": 0.0,
                    "end": 1.0,
                    "start_us": 0,
                    "end_us": 1_000_000,
                    "text": "First line.",
                }
            ]
            script_path = job_dir / "scripts" / "script.json"
            script_path.write_text(
                json.dumps({"approved": True, "segments": segments}),
                encoding="utf-8",
            )
            (job_dir / "templates" / "audio.json").write_text(
                json.dumps({
                    "alignment": {
                        "language": "en", "min_word_confidence": 0.5,
                    }
                }),
                encoding="utf-8",
            )
            (job_dir / "audio" / "voice.wav").write_bytes(b"voice")
            (job_dir / "audio" / "timings.json").write_text(
                json.dumps({"duration": 1.0, "segments": segments}),
                encoding="utf-8",
            )
            (job_dir / "audio" / "captions.srt").write_text(
                render_srt(segments), encoding="utf-8"
            )
            (job_dir / "audio" / "audio_report.md").write_text(
                "ok", encoding="utf-8"
            )
            (job_dir / "audio" / "word_timings.json").write_text(json.dumps({
                "version": "1.0", "method": "whisperx",
                "formal_export_allowed": True,
                "audio_sha256": sha256_file(job_dir / "audio/voice.wav"),
                "script_sha256": sha256_file(script_path), "language": "en",
                "words": [
                    {
                        "word_index": 0, "segment_id": "seg_001", "text": "First",
                        "start_us": 100_000, "end_us": 400_000, "confidence": 0.9,
                    },
                    {
                        "word_index": 1, "segment_id": "seg_001", "text": "line",
                        "start_us": 500_000, "end_us": 900_000, "confidence": 0.9,
                    },
                ],
            }))
            plan_path = job_dir / "audio" / "music_plan.json"

            def errors(plan):
                plan_path.write_text(json.dumps(plan), encoding="utf-8")
                return check_audio(
                    job_dir, probe=lambda _: 1.0,
                    level_probe=valid_level_probe,
                )

            for plan, message in (
                ([], "music_plan must be an object"),
                ({"variants": {}}, "music_plan.variants must be a list of objects"),
                (
                    {"variants": [None]},
                    "music_plan.variants must be a list of objects",
                ),
            ):
                with self.subTest(plan=plan):
                    self.assertIn(message, errors(plan))

            music_file = job_dir / "audio" / "music.wav"
            music_file.write_bytes(b"music")
            variant = {
                "variant_id": "version_001",
                "music_id": "music_001",
                "file": str(music_file),
                "license": "CC0",
                "sha256": sha256_file(music_file),
                "source_start": 0.0,
                "duration": 1.0,
                "match_score": 80,
                "match_reason": "test",
            }
            for field, value, message in (
                ("source_start", True, "selected music source_start is invalid"),
                ("source_start", float("inf"), "selected music source_start is invalid"),
                ("source_start", -1, "selected music source_start is invalid"),
                ("duration", True, "selected music duration is invalid"),
                ("duration", float("nan"), "selected music duration is invalid"),
                ("duration", 0, "selected music duration is invalid"),
                ("match_score", True, "selected music match_score is invalid"),
                ("match_score", float("inf"), "selected music match_score is invalid"),
                ("match_score", -0.1, "selected music match_score is invalid"),
                ("match_score", 100.1, "selected music match_score is invalid"),
            ):
                with self.subTest(field=field, value=value):
                    self.assertIn(
                        message,
                        errors(
                            {"variants": [dict(variant, **{field: value})]}
                        ),
                    )

    def test_prepare_rejects_unapproved_script(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = Path(temp_dir)
            for name in ("scripts", "templates", "audio"):
                (job_dir / name).mkdir()
            script = json.loads(json.dumps(SCRIPT))
            script["approved"] = False
            (job_dir / "scripts" / "script.json").write_text(json.dumps(script))
            (job_dir / "templates" / "audio.json").write_text("{}")

            with self.assertRaisesRegex(ValueError, "script is not approved"):
                prepare_audio(job_dir)

    def test_build_rejects_unapproved_script(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = Path(temp_dir)
            (job_dir / "scripts").mkdir()
            script = json.loads(json.dumps(SCRIPT))
            script["approved"] = False
            (job_dir / "scripts" / "script.json").write_text(json.dumps(script))

            with self.assertRaisesRegex(ValueError, "script is not approved"):
                build_audio(job_dir)

    def test_group_publish_restores_old_formal_outputs_on_failure(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            destination = root / "audio"
            staging = root / "staging"
            destination.mkdir()
            staging.mkdir()
            names = (
                "voice.wav", "segments", "timings.json", "word_timings.json",
                "captions.srt", "music_plan.json", "audio_report.md",
            )
            for name in names:
                if name == "segments":
                    (destination / name).mkdir()
                    (staging / name).mkdir()
                    (destination / name / "seg_001.wav").write_text("old-segment")
                    (staging / name / "seg_001.wav").write_text("new-segment")
                else:
                    (destination / name).write_text(f"old-{name}")
                    (staging / name).write_text(f"new-{name}")
            before = {
                path.relative_to(destination): path.read_bytes()
                for path in destination.rglob("*") if path.is_file()
            }

            def fail_second_new(source, target):
                if source.parent == staging and source.name == "word_timings.json":
                    raise OSError("simulated publish failure")
                source.replace(target)

            with self.assertRaisesRegex(OSError, "simulated"):
                _publish_group(
                    staging,
                    destination,
                    names,
                    replace=fail_second_new,
                )

            self.assertEqual(
                {
                    path.relative_to(destination): path.read_bytes()
                    for path in destination.rglob("*") if path.is_file()
                },
                before,
            )

    def test_failed_loudness_rebuild_preserves_formal_voice_and_prepared_state(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_audio_job(Path(temp_dir), word_count=20, target_duration=10)
            settings_path = job_dir / "templates/audio.json"
            settings = json.loads(settings_path.read_text())
            settings["delivery_reference"] = "explainer_165"
            settings_path.write_text(json.dumps(settings))
            enable_alignment(job_dir)
            prepare_audio(
                job_dir,
                runner=alignment_runner(
                    [
                        {
                            "word": f"word{index}", "start": index * 0.4,
                            "end": index * 0.4 + 0.3, "score": 0.9,
                        }
                        for index in range(20)
                    ],
                    runner=loudness_runner([]),
                ),
                binary_check=lambda _: None,
            )
            (job_dir / "audio/music_selection.json").write_text(
                json.dumps({"brief": {}, "rankings": []})
            )
            build_audio(job_dir)
            voice_path = job_dir / "audio/voice.wav"
            state_path = job_dir / "audio/prepared/state.json"
            before = (voice_path.read_bytes(), state_path.read_bytes())
            settings["tts"]["voice"] = "changed-voice"
            settings_path.write_text(json.dumps(settings))

            with self.assertRaisesRegex(
                ValueError, "normalized voice loudness is outside target",
            ):
                prepare_audio(
                    job_dir,
                    runner=loudness_runner([], output_i=-14.99),
                    binary_check=lambda _: None,
                )

            self.assertEqual(
                (voice_path.read_bytes(), state_path.read_bytes()), before,
            )

    def test_prepare_reuses_only_matching_intact_narration(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = Path(temp_dir) / "job"
            library = Path(temp_dir) / "library"
            for name in ("scripts", "templates", "audio"):
                (job_dir / name).mkdir(parents=True, exist_ok=True)
            (library / "tracks").mkdir(parents=True)
            (library / "tracks" / "music.wav").write_bytes(b"music")
            (library / "tracks" / "corrupt.wav").write_bytes(b"corrupt")
            (job_dir / "scripts" / "script.json").write_text(json.dumps(SCRIPT))
            settings = {
                "tts": {
                    "command": ["python", "-m", "mlx_audio.tts.generate"],
                    "model": "mlx-community/Kokoro-82M-4bit",
                    "voice": "af_heart",
                    "language": "a",
                    "speed": 1.0,
                },
                "pause_ms": 120,
                "variant_count": 2,
                "allowed_licenses": ["CC0"],
                "delivery_reference": "explainer_165",
            }
            (job_dir / "templates" / "audio.json").write_text(json.dumps(settings))
            (library / "music.json").write_text(
                json.dumps(
                    {
                        "version": "1.0",
                        "tracks": [
                            {
                                "music_id": "music_001",
                                "file": "tracks/music.wav",
                                "duration": 30.0,
                                "licensed": True,
                                "license": "CC0",
                                "instrumental": True,
                                "moods": ["clean"],
                            },
                            {
                                "music_id": "corrupt",
                                "file": "tracks/corrupt.wav",
                                "licensed": True,
                                "license": "CC0",
                                "instrumental": True,
                                "moods": ["clean"],
                            }
                        ],
                    }
                )
            )
            commands = []

            def fake_run(command, **_):
                commands.append(command)
                loudness = mock_loudnorm(command)
                if loudness:
                    return loudness
                if "mlx_audio.tts.generate" in command:
                    output = Path(command[command.index("--output_path") + 1])
                    output.mkdir(parents=True, exist_ok=True)
                    (output / "audio.wav").write_bytes(b"tts")
                    return SimpleNamespace(stdout="")
                if command[0] == "ffprobe":
                    if command[-1].endswith("corrupt.wav"):
                        raise subprocess.CalledProcessError(1, command)
                    duration = (
                        "30.0" if "library" in command[-1]
                        else "3.2" if Path(command[-1]).name == "voice.wav"
                        else "1.0"
                    )
                    return SimpleNamespace(
                        stdout=f'{{"format":{{"duration":"{duration}"}}}}'
                    )
                Path(command[-1]).parent.mkdir(parents=True, exist_ok=True)
                Path(command[-1]).write_bytes(b"wav")
                return SimpleNamespace(stdout="")

            first = prepare_audio(
                job_dir,
                music_library=library,
                runner=fake_run,
                binary_check=lambda _: None,
            )
            commands.clear()
            second = prepare_audio(
                job_dir,
                music_library=library,
                runner=fake_run,
                binary_check=lambda _: None,
            )

            self.assertFalse(first["cached"])
            self.assertTrue(second["cached"])
            self.assertFalse(
                any("mlx_audio.tts.generate" in command for command in commands)
            )
            self.assertTrue(
                (job_dir / "audio" / "prepared" / "voice.wav").is_file()
            )
            self.assertTrue(
                (job_dir / "audio" / "music_candidates.json").is_file()
            )
            candidates = json.loads(
                (job_dir / "audio" / "music_candidates.json").read_text()
            )
            self.assertEqual(
                candidates["rejected"]["corrupt"],
                ["music file unreadable"],
            )
            self.assertFalse((job_dir / "audio" / "voice.wav").exists())

            settings["tts"]["speed"] = 1.1
            (job_dir / "templates" / "audio.json").write_text(json.dumps(settings))
            commands.clear()
            third = prepare_audio(
                job_dir,
                music_library=library,
                runner=fake_run,
                binary_check=lambda _: None,
            )

            self.assertFalse(third["cached"])
            self.assertTrue(
                any("mlx_audio.tts.generate" in command for command in commands)
            )
            (job_dir / "audio" / "prepared" / "voice.wav").write_bytes(b"tampered")
            commands.clear()

            fourth = prepare_audio(
                job_dir,
                music_library=library,
                runner=fake_run,
                binary_check=lambda _: None,
            )

            self.assertFalse(fourth["cached"])
            self.assertTrue(
                any("mlx_audio.tts.generate" in command for command in commands)
            )

    def test_prepare_uses_absolute_paths_in_ffmpeg_concat_manifest(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job_dir = root / "job"
            for name in ("scripts", "templates", "audio"):
                (job_dir / name).mkdir(parents=True, exist_ok=True)
            (job_dir / "scripts" / "script.json").write_text(json.dumps(SCRIPT))
            (job_dir / "templates" / "audio.json").write_text(
                json.dumps(
                    {
                        "tts": {
                            "command": ["python", "-m", "mlx_audio.tts.generate"],
                            "model": "model",
                            "voice": "voice",
                            "language": "a",
                            "speed": 1.0,
                        },
                        "pause_ms": 120,
                        "delivery_reference": "explainer_165",
                    }
                )
            )
            concat_paths = []

            def fake_run(command, **_):
                loudness = mock_loudnorm(command)
                if loudness:
                    return loudness
                if "mlx_audio.tts.generate" in command:
                    output = Path(command[command.index("--output_path") + 1])
                    output.mkdir(parents=True, exist_ok=True)
                    (output / "audio.wav").write_bytes(b"tts")
                    return SimpleNamespace(stdout="")
                if command[0] == "ffprobe":
                    duration = "3.2" if Path(command[-1]).name == "voice.wav" else "1.0"
                    return SimpleNamespace(stdout=f'{{"format":{{"duration":"{duration}"}}}}')
                if "-f" in command and command[command.index("-f") + 1] == "concat":
                    manifest = Path(command[command.index("-i") + 1])
                    concat_paths.extend(
                        Path(line[6:-1])
                        for line in manifest.read_text().splitlines()
                    )
                Path(command[-1]).parent.mkdir(parents=True, exist_ok=True)
                Path(command[-1]).write_bytes(b"wav")
                return SimpleNamespace(stdout="")

            previous = Path.cwd()
            os.chdir(root)
            try:
                prepare_audio(
                    Path("job"),
                    runner=fake_run,
                    binary_check=lambda _: None,
                )
            finally:
                os.chdir(previous)

            self.assertTrue(concat_paths)
            self.assertTrue(all(path.is_absolute() for path in concat_paths))

    def test_cli_routes_audio_check(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = Path(temp_dir)
            for name in ("audio", "materials", "render", "scripts", "templates"):
                (job_dir / name).mkdir()
            (job_dir / "job.json").write_text('{"job_id":"test"}')
            (job_dir / "product.md").write_text("# Test\n")
            (job_dir / "scripts" / "script.json").write_text(json.dumps(SCRIPT))

            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tiktok_remix",
                    "audio",
                    "check",
                    str(job_dir),
                ],
                check=False,
                capture_output=True,
                text=True,
            )

            self.assertEqual(result.returncode, 1)
            self.assertIn("missing audio output: voice.wav", result.stdout)

    def test_cli_exposes_audio_prepare(self):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "tiktok_remix",
                "audio",
                "prepare",
                "--help",
            ],
            check=False,
            capture_output=True,
            text=True,
        )

        self.assertEqual(result.returncode, 0)
        self.assertIn("--music-library", result.stdout)

    def test_builds_local_mlx_audio_command(self):
        command = build_tts_command(
            ["python", "-m", "mlx_audio.tts.generate"],
            {
                "model": "mlx-community/Kokoro-82M-4bit",
                "voice": "af_heart",
                "language": "a",
                "speed": 1.05,
            },
            "First line.",
            Path("/tmp/seg_001"),
        )

        self.assertEqual(
            command,
            [
                "python",
                "-m",
                "mlx_audio.tts.generate",
                "--model",
                "mlx-community/Kokoro-82M-4bit",
                "--text",
                "First line.",
                "--voice",
                "af_heart",
                "--lang_code",
                "a",
                "--speed",
                "1.05",
                "--output_path",
                "/tmp/seg_001",
            ],
        )

    def test_writes_timing_caption_and_music_metadata(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = Path(temp_dir)
            (job_dir / "audio").mkdir()
            tracks = [
                {
                    "music_id": "music_001",
                    "file": "tracks/music_001.wav",
                    "duration": 30.0,
                }
            ]
            rankings = [
                {
                    "music_id": "music_001",
                    "score": 88,
                    "reason": "matches the fast product demo",
                }
            ]
            brief = {
                "moods": ["energetic"],
                "energy": 4,
                "bpm_range": [105, 125],
                "instrumental_required": True,
                "avoid": [],
            }

            result = write_audio_metadata(
                job_dir,
                SCRIPT,
                [1.0, 2.0],
                pause_ms=120,
                brief=brief,
                tracks=tracks,
                rankings=rankings,
                variant_count=2,
            )

            timings = json.loads((job_dir / "audio" / "timings.json").read_text())
            music = json.loads((job_dir / "audio" / "music_plan.json").read_text())
            self.assertEqual(timings["duration"], 3.12)
            self.assertEqual(len(music["variants"]), 2)
            self.assertEqual(result["duration"], 3.12)
            self.assertTrue((job_dir / "audio" / "captions.srt").read_text().endswith("\n"))

    def test_refuses_empty_plan_when_music_is_required(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = Path(temp_dir)
            (job_dir / "audio").mkdir()

            with self.assertRaisesRegex(ValueError, "music is required"):
                write_audio_metadata(
                    job_dir,
                    SCRIPT,
                    [1.0, 2.0],
                    pause_ms=120,
                    brief={"moods": [], "energy": 1, "bpm_range": [0, 0],
                           "instrumental_required": True},
                    tracks=[],
                    rankings=[],
                    variant_count=1,
                    music_required=True,
                )

    def test_builds_voice_and_metadata_with_local_commands(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = Path(temp_dir) / "job"
            library = Path(temp_dir) / "music-library"
            for name in ("scripts", "templates", "audio"):
                (job_dir / name).mkdir(parents=True, exist_ok=True)
            library.mkdir()
            build_script = json.loads(json.dumps(SCRIPT))
            (job_dir / "scripts" / "script.json").write_text(
                json.dumps(build_script)
            )
            (job_dir / "templates" / "audio.json").write_text(
                json.dumps(
                    {
                        "tts": {
                            "command": ["python", "-m", "mlx_audio.tts.generate"],
                            "model": "mlx-community/Kokoro-82M-4bit",
                            "voice": "af_heart",
                            "language": "a",
                            "speed": 1.0,
                        },
                        "pause_ms": 120,
                        "delivery_reference": "explainer_165",
                        "variant_count": 2,
                        "allowed_licenses": ["CC0", "CC-BY"],
                    }
                )
            )
            (job_dir / "audio" / "music_selection.json").write_text(
                json.dumps(
                    {
                        "brief": {
                            "moods": ["energetic"],
                            "energy": 4,
                            "bpm_range": [105, 125],
                            "instrumental_required": True,
                            "minimum_track_duration": 8,
                            "avoid": [],
                        },
                        "rankings": [
                            {
                                "music_id": "missing",
                                "score": 99,
                                "reason": "must be rejected because the file is missing",
                            },
                            {
                                "music_id": "music_001",
                                "score": 88,
                                "reason": "matches the product demo",
                            }
                        ],
                    }
                )
            )
            (library / "music.json").write_text(
                json.dumps(
                    {
                        "version": "1.0",
                        "tracks": [
                            {
                                "music_id": "missing",
                                "file": "tracks/missing.wav",
                                "duration": 30.0,
                                "licensed": True,
                                "license": "CC0",
                                "instrumental": True,
                                "moods": ["energetic"],
                            },
                            {
                                "music_id": "music_001",
                                "file": "tracks/music_001.wav",
                                "duration": 30.0,
                                "licensed": True,
                                "license": "CC0",
                                "instrumental": True,
                                "moods": ["energetic"],
                            }
                        ],
                    }
                )
            )
            (library / "tracks").mkdir()
            (library / "tracks" / "music_001.wav").write_bytes(b"music")
            enable_alignment(job_dir)

            def fake_run(command, **_):
                loudness = mock_loudnorm(command)
                if loudness:
                    return loudness
                aligned = mock_alignment(command, [
                    {"word": "First", "start": 0.1, "end": 0.4, "score": 0.9},
                    {"word": "line", "start": 0.5, "end": 0.9, "score": 0.9},
                    {"word": "Second", "start": 1.3, "end": 1.6, "score": 0.9},
                    {"word": "line", "start": 1.7, "end": 2.1, "score": 0.9},
                ])
                if aligned:
                    return aligned
                if "mlx_audio.tts.generate" in command:
                    output = Path(command[command.index("--output_path") + 1])
                    output.mkdir(parents=True, exist_ok=True)
                    (output / "audio_000.wav").write_bytes(b"tts")
                    return SimpleNamespace(stdout="")
                if command[0] == "ffprobe":
                    duration = (
                        "30.0" if "music-library" in command[-1]
                        else "3.2" if Path(command[-1]).name == "voice.wav"
                        else "1.0"
                    )
                    return SimpleNamespace(
                        stdout=f'{{"format":{{"duration":"{duration}"}}}}'
                    )
                Path(command[-1]).parent.mkdir(parents=True, exist_ok=True)
                Path(command[-1]).write_bytes(b"wav")
                return SimpleNamespace(stdout="")

            prepared = prepare_audio(
                job_dir,
                music_library=library,
                runner=fake_run,
                binary_check=lambda _: None,
            )
            music_file = library / "tracks" / "music_001.wav"
            music_file.write_bytes(b"changed")
            with self.assertRaisesRegex(RuntimeError, "music source changed"):
                build_audio(job_dir)
            self.assertFalse((job_dir / "audio" / "voice.wav").exists())
            music_file.write_bytes(b"music")
            result = build_audio(job_dir)

            self.assertFalse(prepared["cached"])
            self.assertEqual(result, {"duration": 3.2, "variants": 2})
            self.assertTrue((job_dir / "audio" / "voice.wav").is_file())
            self.assertTrue((job_dir / "audio" / "segments" / "seg_001.wav").is_file())
            report = (job_dir / "audio" / "audio_report.md").read_text()
            self.assertIn("Source integrity", report)
            self.assertIn("missing: music file missing", report)
            self.assertIn("music_001 [CC0]", report)
            music_plan = json.loads(
                (job_dir / "audio" / "music_plan.json").read_text()
            )
            self.assertEqual(
                {item["music_id"] for item in music_plan["variants"]},
                {"music_001"},
            )
            self.assertEqual(music_plan["variants"][0]["license"], "CC0")
            self.assertEqual(
                music_plan["variants"][0]["sha256"],
                sha256_file(library / "tracks" / "music_001.wav"),
            )
            media_probe = lambda path: (
                30.0 if path.name == "music_001.wav"
                else 3.2 if path.name == "voice.wav"
                else 1.0
            )
            self.assertEqual(
                check_audio(
                    job_dir, probe=media_probe, level_probe=valid_level_probe,
                ),
                [],
            )

            script_path = job_dir / "scripts" / "script.json"
            checked_script = json.loads(script_path.read_text())
            checked_script["approved"] = False
            script_path.write_text(json.dumps(checked_script))
            self.assertIn(
                "script is not approved",
                check_audio(
                    job_dir, probe=media_probe, level_probe=valid_level_probe,
                ),
            )
            checked_script["approved"] = True
            script_path.write_text(json.dumps(checked_script))

            formal_segment = job_dir / "audio" / "segments" / "seg_001.wav"
            prepared_segment = (
                job_dir / "audio" / "prepared" / "segments" / "seg_001.wav"
            )
            formal_before = formal_segment.read_bytes()
            prepared_before = prepared_segment.read_bytes()
            state_path = job_dir / "audio" / "prepared" / "state.json"
            state = json.loads(state_path.read_text())
            segment_digest = state["prepared_sha256"].pop(
                "segments/seg_001.wav"
            )
            state_path.write_text(json.dumps(state))
            prepared_segment.write_bytes(b"tampered")
            with self.assertRaisesRegex(
                RuntimeError, "prepared narration state incomplete"
            ):
                build_audio(job_dir)
            self.assertEqual(formal_segment.read_bytes(), formal_before)
            state["prepared_sha256"]["segments/seg_001.wav"] = segment_digest
            state_path.write_text(json.dumps(state))
            prepared_segment.write_bytes(prepared_before)

            music_plan["variants"][0]["variant_id"] = "audio_variant_001"
            (job_dir / "audio" / "music_plan.json").write_text(
                json.dumps(music_plan)
            )
            self.assertIn(
                "invalid music variant id: audio_variant_001",
                check_audio(
                    job_dir, probe=media_probe, level_probe=valid_level_probe,
                ),
            )
            music_plan["variants"][0]["variant_id"] = "version_001"
            (job_dir / "audio" / "music_plan.json").write_text(
                json.dumps(music_plan)
            )

            captions = job_dir / "audio" / "captions.srt"
            original_captions = captions.read_text()
            captions.write_text("wrong\n")
            self.assertIn(
                "captions do not match timings",
                check_audio(
                    job_dir, probe=media_probe, level_probe=valid_level_probe,
                ),
            )
            captions.write_text(original_captions)

            music_file.write_bytes(b"changed")
            self.assertIn(
                "music hash mismatch: music_001",
                check_audio(
                    job_dir, probe=media_probe, level_probe=valid_level_probe,
                ),
            )
            music_file.write_bytes(b"music")

            del music_plan["variants"][0]["license"]
            (job_dir / "audio" / "music_plan.json").write_text(
                json.dumps(music_plan)
            )
            self.assertIn(
                "music variant 1 missing required field: license",
                check_audio(
                    job_dir, probe=media_probe, level_probe=valid_level_probe,
                ),
            )
            music_plan["variants"][0]["license"] = "CC0"

            music_plan["variants"][0]["source_start"] = 29.0
            (job_dir / "audio" / "music_plan.json").write_text(
                json.dumps(music_plan)
            )
            self.assertIn(
                "music range exceeds source: music_001",
                check_audio(
                    job_dir, probe=media_probe, level_probe=valid_level_probe,
                ),
            )
            settings_path = job_dir / "templates" / "audio.json"
            settings = json.loads(settings_path.read_text())
            settings["music_required"] = True
            settings_path.write_text(json.dumps(settings))
            music_plan["variants"] = []
            (job_dir / "audio" / "music_plan.json").write_text(
                json.dumps(music_plan)
            )
            self.assertIn(
                "music is required but music plan is empty",
                check_audio(
                    job_dir, probe=media_probe, level_probe=valid_level_probe,
                ),
            )

            timings = json.loads((job_dir / "audio" / "timings.json").read_text())
            timings["segments"][1]["start"] = 0.5
            (job_dir / "audio" / "timings.json").write_text(json.dumps(timings))
            self.assertIn(
                "timing overlap: seg_002",
                check_audio(
                    job_dir, probe=lambda _: 2.12,
                    level_probe=valid_level_probe,
                ),
            )


if __name__ == "__main__":
    unittest.main()
