from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import unicodedata
from datetime import datetime
from math import isfinite
from pathlib import Path

from tiktok_remix.assets import build_asset_manifest
from tiktok_remix.framework import job_file, load_job, regular_file, schema_matches, sha256_path, utc_now
from tiktok_remix.io import atomic_write_json
from tiktok_remix.materials import require_binary, sha256_file
from tiktok_remix.review import approval_is_current
from tiktok_remix.scripts import _read_v2_artifact, _read_v2_object


_MULTI_VOICE_DURATION_RANGE_US = (30_000_000, 50_000_000)


def validate_multi_voice_duration(duration_us: int) -> int:
    """Return one approved multi-voice duration in integer microseconds."""
    minimum, maximum = _MULTI_VOICE_DURATION_RANGE_US
    if (
        isinstance(duration_us, bool)
        or not isinstance(duration_us, int)
        or not minimum <= duration_us <= maximum
    ):
        raise ValueError(
            "multi-voice duration (target duration) must be an integer from 30 to 50 seconds"
        )
    return duration_us


def validate_music_variants(music_plan: dict) -> list[dict]:
    if not isinstance(music_plan, dict):
        raise ValueError("music_plan must be an object")
    variants = music_plan.get("variants")
    if not isinstance(variants, list) or any(
        not isinstance(variant, dict) for variant in variants
    ):
        raise ValueError("music_plan.variants must be a list of objects")
    required = {
        "variant_id",
        "music_id",
        "file",
        "license",
        "sha256",
        "source_start",
        "duration",
        "match_score",
        "match_reason",
    }
    for index, variant in enumerate(variants, 1):
        missing = sorted(required - variant.keys())
        if missing:
            raise ValueError(
                f"music variant {index} missing required field: {missing[0]}"
            )
        if (
            not isinstance(variant["variant_id"], str)
            or index > 999
            or variant["variant_id"] != f"version_{index:03d}"
        ):
            raise ValueError(f"invalid music variant id: {variant['variant_id']}")
        for field in ("music_id", "license"):
            if not isinstance(variant[field], str) or not variant[field]:
                raise ValueError(f"selected music {field} is invalid")
        if not isinstance(variant["file"], str) or not variant["file"]:
            raise ValueError("selected music path is invalid")
        sha256 = variant["sha256"]
        if (
            not isinstance(sha256, str)
            or len(sha256) != 64
            or any(character not in "0123456789abcdef" for character in sha256)
        ):
            raise ValueError("music variant SHA-256 is invalid")
        source_start = variant["source_start"]
        if (
            isinstance(source_start, bool)
            or not isinstance(source_start, (int, float))
            or not isfinite(source_start)
            or source_start < 0
        ):
            raise ValueError("selected music source_start is invalid")
        duration = variant["duration"]
        if (
            isinstance(duration, bool)
            or not isinstance(duration, (int, float))
            or not isfinite(duration)
            or duration <= 0
        ):
            raise ValueError("selected music duration is invalid")
        match_score = variant["match_score"]
        if (
            isinstance(match_score, bool)
            or not isinstance(match_score, (int, float))
            or not isfinite(match_score)
            or not 0 <= match_score <= 100
        ):
            raise ValueError("selected music match_score is invalid")
        if not isinstance(variant["match_reason"], str):
            raise ValueError("selected music match_reason is invalid")
    return variants


def build_timing_records(
    script: dict, durations: list = None, pause_ms: int = 120, *,
    durations_us: list = None, pause_us: int = None,
    slot_durations_us: list[int] = None,
) -> list:
    segments = script["segments"]
    if (durations is None) == (durations_us is None):
        raise ValueError("provide exactly one of durations or durations_us")
    measured = durations if durations is not None else durations_us
    if len(segments) != len(measured):
        raise ValueError("duration count does not match script segments")
    if slot_durations_us is not None and len(slot_durations_us) != len(segments):
        raise ValueError("slot duration count does not match script segments")

    if pause_us is not None:
        if isinstance(pause_us, bool) or not isinstance(pause_us, int) or pause_us < 0:
            raise ValueError("pause_us must be a non-negative integer")
    elif isinstance(pause_ms, bool) or not isinstance(pause_ms, int) or pause_ms < 0:
        raise ValueError("pause_ms must be a non-negative integer")
    cursor_us = 0
    records = []
    pause_us = pause_ms * 1000 if pause_us is None else pause_us
    for index, (segment, duration) in enumerate(zip(segments, measured)):
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not isfinite(duration) or duration <= 0:
            raise ValueError("segment duration must be positive")
        measured_us = duration if durations_us is not None else round(duration * 1_000_000)
        if not isinstance(measured_us, int) or measured_us <= 0:
            raise ValueError("segment duration must be positive")
        start_us = cursor_us
        end_us = start_us + measured_us
        records.append(
            {
                "segment_id": segment["segment_id"],
                "start_us": start_us,
                "end_us": end_us,
                "duration_us": measured_us,
                # Legacy aliases remain until Smart Remixer consumes integer clocks.
                "start": start_us / 1_000_000,
                "end": end_us / 1_000_000,
                "text": segment["text"],
            }
        )
        if slot_durations_us is None:
            cursor_us = end_us + pause_us
        else:
            slot_us = slot_durations_us[index]
            if measured_us > slot_us:
                raise ValueError("narration exceeds approved segment slot")
            cursor_us = start_us + slot_us
    return records


def _srt_time(seconds: float) -> str:
    milliseconds = round(seconds * 1000)
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    whole_seconds, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02}:{minutes:02}:{whole_seconds:02},{milliseconds:03}"


def render_srt(segments: list) -> str:
    def seconds(item: dict, side: str) -> float:
        microseconds = f"{side}_us"
        return item[microseconds] / 1_000_000 if microseconds in item else item[side]

    blocks = [
        f"{index}\n{_srt_time(seconds(item, 'start'))} --> "
        f"{_srt_time(seconds(item, 'end'))}\n"
        f"{item['text']}"
        for index, item in enumerate(segments, 1)
    ]
    return "\n\n".join(blocks) + "\n"


def eligible_music(
    tracks: list,
    brief: dict,
    allowed_licenses: set,
) -> tuple:
    accepted = []
    rejected = {}
    avoided = set(brief.get("avoid", []))
    minimum_duration = brief.get("minimum_track_duration", 0)
    for track in tracks:
        reasons = []
        if not track.get("licensed") or track.get("license") not in allowed_licenses:
            reasons.append("license not allowed")
        if brief.get("instrumental_required") and not track.get("instrumental"):
            reasons.append("vocals not allowed")
        if track.get("duration", 0) < minimum_duration:
            reasons.append("track too short")
        if avoided.intersection(track.get("moods", [])):
            reasons.append("avoided mood")
        if reasons:
            rejected[track["music_id"]] = reasons
        else:
            accepted.append(track)
    return accepted, rejected


def assign_music(
    tracks: list,
    rankings: list,
    variant_count: int,
    duration: float,
) -> list:
    by_id = {track["music_id"]: track for track in tracks}
    ranked = [
        ranking
        for ranking in rankings
        if ranking.get("music_id") in by_id
        and by_id[ranking["music_id"]].get("duration", 0) >= duration
    ]
    ranked.sort(key=lambda item: (-max(0, min(100, item.get("score", 0))), item["music_id"]))
    if not ranked:
        return []

    chosen = [ranked[index % len(ranked)] for index in range(variant_count)]
    totals = {
        music_id: sum(item["music_id"] == music_id for item in chosen)
        for music_id in {item["music_id"] for item in chosen}
    }
    seen = {music_id: 0 for music_id in totals}
    assignments = []
    for index, ranking in enumerate(chosen, 1):
        music_id = ranking["music_id"]
        track = by_id[music_id]
        occurrence = seen[music_id]
        seen[music_id] += 1
        max_start = max(0.0, track["duration"] - duration)
        divisor = max(1, totals[music_id] - 1)
        assignment = {
            "variant_id": f"version_{index:03}",
            "music_id": music_id,
            "file": track["file"],
            "source_start": round(max_start * occurrence / divisor, 3),
            "duration": duration,
            "match_score": max(0, min(100, ranking.get("score", 0))),
            "match_reason": ranking.get("reason", ""),
        }
        for key in (
            "source",
            "license",
            "license_url",
            "attribution",
            "source_page",
            "sha256",
        ):
            if track.get(key) is not None:
                assignment[key] = track[key]
        assignments.append(assignment)
    return assignments


def build_tts_command(
    executable: list,
    settings: dict,
    text: str,
    output_path,
) -> list:
    return executable + [
        "--model",
        settings["model"],
        "--text",
        text,
        "--voice",
        settings["voice"],
        "--lang_code",
        settings["language"],
        "--speed",
        str(settings.get("speed", 1.0)),
        "--output_path",
        str(output_path),
    ]


def _write_text(path, content: str) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def write_audio_metadata(
    job_dir,
    script: dict,
    durations: list,
    pause_ms: int,
    brief: dict,
    tracks: list,
    rankings: list,
    variant_count: int,
    music_required: bool = False,
    output_dir=None,
    *,
    pause_us: int = None,
    tail_us: int = 0,
    timing_document: dict = None,
) -> dict:
    audio_dir = output_dir or job_dir / "audio"
    if isinstance(tail_us, bool) or not isinstance(tail_us, int) or tail_us < 0:
        raise ValueError("tail_us must be a non-negative integer")
    if timing_document is None:
        timings = build_timing_records(script, durations, pause_ms, pause_us=pause_us)
        duration_us = (timings[-1]["end_us"] if timings else 0) + tail_us
        duration = duration_us / 1_000_000
        timing_document = {
            "version": "1.0",
            "duration": duration,
            "duration_us": duration_us,
            "segments": timings,
        }
    else:
        timings = timing_document["segments"]
        duration = timing_document["duration"]
    variants = assign_music(tracks, rankings, variant_count, duration)
    if music_required and not variants:
        raise ValueError("music is required but no eligible ranked track exists")
    music_document = {
        "version": "1.0",
        "script_id": script["script_id"],
        "brief": brief,
        "variants": variants,
    }
    _write_text(
        audio_dir / "timings.json",
        json.dumps(timing_document, indent=2, ensure_ascii=False) + "\n",
    )
    _write_text(audio_dir / "captions.srt", render_srt(timings))
    _write_text(
        audio_dir / "music_plan.json",
        json.dumps(music_document, indent=2, ensure_ascii=False) + "\n",
    )
    return {"duration": duration, "variants": len(variants)}


_AUDIO_PLAN_FIELDS = {
    "version", "audio_plan_id", "script_id", "script_revision",
    "scene_plan_id", "scene_plan_revision", "duration_us", "pause_us",
    "segments", "tts", "assets", "approved_voice",
}
_AUDIO_KINDS = {"voice", "voice_segment", "caption", "word_timings", "music", "sfx"}
_ASSET_FIELDS = {
    "asset_id", "kind", "file", "sha256", "duration_us", "segment_id",
    "loudness_lufs", "true_peak_db", "licensed", "license", "license_url",
    "title", "author", "attribution", "instrumental", "source", "source_page",
    "direct_download_url", "retrieved_at", "source_start_us",
}
_DURATION_TOLERANCE_US = 50_000
_LOUDNESS_TARGET_LUFS = -16.0
_LOUDNESS_TRUE_PEAK_DB = -1.0
_LOUDNESS_NORMALIZATION_TRUE_PEAK_DB = -1.2
_NARRATION_ALGORITHM_VERSION = "6"
_PAUSE_PROFILES = {
    "crisp": ((120_000, 120_000, 120_000, 120_000), 120_000),
    "balanced": ((240_000, 240_000, 240_000, 240_000), 240_000),
    "warm": ((300_000, 450_000, 300_000, 450_000), 300_000),
}


def _measured_audio_duration_us(path: Path) -> int:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
        check=True, capture_output=True, text=True,
    )
    return round(float(json.loads(result.stdout)["format"]["duration"]) * 1_000_000)


def _v2_audio_inputs(job_dir: Path):
    job = load_job(job_dir)
    script = _read_v2_artifact(
        job_dir, "artifacts/03_script/script.json", "script.schema.json",
        "script", job["job_id"],
    )
    scene_plan = _read_v2_artifact(
        job_dir, "artifacts/04_scene_plan/scene_plan.json", "scene-plan.schema.json",
        "scene_plan", job["job_id"],
    )
    template_path = job_file(job_dir, job.get("templates", {}).get("audio"))
    template = _read_v2_object(regular_file(template_path, "audio template"), "audio template")
    return job, script, scene_plan, template, template_path


def _v2_timings(script: dict, plan: dict) -> tuple[list[dict], list[str]]:
    """Resolve the only two supported Stage 5 clocks."""
    version = plan.get("version")
    segments = plan.get("segments")
    expected = script.get("segments", [])
    if not isinstance(segments, list) or len(segments) != len(expected):
        return [], ["audio segment count does not match script"]
    if version == "1.0":
        pause = plan.get("pause_us")
        if isinstance(pause, bool) or not isinstance(pause, int) or pause < 0:
            return [], ["pause_us must be a non-negative integer"]
        errors, durations = [], []
        for index, (segment, approved) in enumerate(zip(segments, expected), 1):
            if not isinstance(segment, dict) or set(segment) != {"segment_id", "duration_us"}:
                errors.append(f"audio segment {index} is invalid")
                continue
            if segment.get("segment_id") != approved.get("segment_id"):
                errors.append(f"audio segment {index} id does not match script")
            duration = segment.get("duration_us")
            if isinstance(duration, bool) or not isinstance(duration, int) or duration <= 0:
                errors.append(f"audio segment {index} duration_us is invalid")
            else:
                durations.append(duration)
        return (
            build_timing_records(script, durations_us=durations, pause_us=pause)
            if not errors else [], errors
        )
    if version != "1.1":
        return [], ["audio plan version is invalid"]
    if "pause_us" in plan:
        return [], ["audio plan 1.1 must not contain pause_us"]
    records, errors, previous_end = [], [], 0
    for index, (segment, approved) in enumerate(zip(segments, expected), 1):
        required = {"segment_id", "start_us", "end_us", "duration_us"}
        if not isinstance(segment, dict) or set(segment) != required:
            errors.append(f"audio segment {index} is invalid")
            continue
        if segment["segment_id"] != approved.get("segment_id"):
            errors.append(f"audio segment {index} id does not match script")
        start, end, duration = (segment[name] for name in ("start_us", "end_us", "duration_us"))
        if any(isinstance(value, bool) or not isinstance(value, int) for value in (start, end, duration)):
            errors.append(f"audio segment {index} clock is invalid")
            continue
        if (index == 1 and start != 0) or start < previous_end or end <= start or end - start != duration:
            errors.append(f"audio segment {index} clock is invalid")
            continue
        total = plan.get("duration_us")
        if isinstance(total, int) and not isinstance(total, bool) and end > total:
            errors.append(f"audio segment {index} exceeds approved timeline")
            continue
        records.append({**segment, "text": approved["text"]})
        previous_end = end
    return (records if not errors else []), errors


def _approved_voice_issues(job_dir: Path, plan: dict, kinds: dict) -> list[str]:
    """Bind Audio Plan 1.1 to one current, human-approved Legacy asset set."""
    if plan.get("version") != "1.1":
        return []
    reference = plan.get("approved_voice")
    required = {"batch_job", "slot_id", "voice_id"}
    if not isinstance(reference, dict) or set(reference) != required:
        return ["approved multi-voice identity is required"]
    try:
        jobs_root = next(
            (path for path in (Path(job_dir), *Path(job_dir).parents) if path.name == "jobs"),
            None,
        )
        if jobs_root is None:
            raise ValueError("V2 job must be inside the repository jobs directory")
        batch = job_file(jobs_root, reference["batch_job"])
        if batch.is_symlink() or not batch.is_dir():
            raise ValueError("approved batch must be a real repository directory")
        from tiktok_remix.multi_voice import load_validated_audio_handoff
        handoff = load_validated_audio_handoff(batch)
        matches = [
            item for item in handoff["assets"]
            if item["slot_id"] == reference["slot_id"]
            and item["voice_id"] == reference["voice_id"]
        ]
        if len(matches) != 1:
            raise ValueError("approved slot and voice do not match current Gate 4")
        approved = matches[0]
        voices = kinds.get("voice", [])
        words = kinds.get("word_timings", [])
        if len(voices) != 1 or voices[0].get("sha256") != approved["voice_sha256"]:
            raise ValueError("candidate voice does not match approved voice")
        if len(words) != 1:
            raise ValueError("candidate word timings do not match approved voice")
        approved_word_path = regular_file(
            job_file(batch, approved["word_timings_path"]), "approved word timings",
        )
        if sha256_file(approved_word_path) != approved["word_timings_sha256"]:
            raise ValueError("approved word timings hash mismatch")
        candidate_word_path = regular_file(
            job_file(job_dir, words[0]["file"]), "candidate word timings",
        )
        if sha256_file(candidate_word_path) != words[0].get("sha256"):
            raise ValueError("candidate word timings hash mismatch")
        approved_words = json.loads(approved_word_path.read_text(encoding="utf-8"))
        candidate_words = json.loads(candidate_word_path.read_text(encoding="utf-8"))
        if {**candidate_words, "script_sha256": approved_words.get("script_sha256")} != approved_words:
            raise ValueError("candidate word timings do not match approved voice")
        if Path(plan.get("tts", {}).get("voice", "")).stem != reference["voice_id"]:
            raise ValueError("selected TTS voice does not match approved voice")
        timing_path = regular_file(
            job_file(batch, approved["timings_path"]), "approved timings",
        )
        if sha256_file(timing_path) != approved["timings_sha256"]:
            raise ValueError("approved timings hash mismatch")
        timing_document = json.loads(timing_path.read_text(encoding="utf-8"))
        expected = [
            {key: item[key] for key in ("segment_id", "start_us", "end_us", "duration_us")}
            for item in timing_document["segments"]
        ]
        if plan.get("segments") != expected:
            raise ValueError("explicit timings do not match approved voice")
    except (ImportError, KeyError, OSError, TypeError, ValueError, json.JSONDecodeError) as error:
        return [f"approved multi-voice identity is invalid: {error}"]
    return []


def validate_audio_plan(job_dir: Path, plan: dict) -> list[str]:
    """Validate the Stage 5 candidate against current approved artifacts and assets."""
    job_dir = Path(job_dir)
    _, script, scene_plan, template, _ = _v2_audio_inputs(job_dir)
    if not isinstance(plan, dict):
        return ["audio plan must be an object"]
    issues = []
    unknown = set(plan) - _AUDIO_PLAN_FIELDS
    if unknown:
        issues.append(f"unknown audio plan field: {sorted(unknown)[0]}")
    if plan.get("version") not in {"1.0", "1.1"}:
        issues.append("audio plan version is invalid")
    if not re.fullmatch(r"audio_plan_[0-9]{3}", str(plan.get("audio_plan_id", ""))):
        issues.append("audio_plan_id is invalid")
    expected_links = (
        ("script_id", script.get("script_id")),
        ("script_revision", script.get("revision")),
        ("scene_plan_id", scene_plan.get("scene_plan_id")),
        ("scene_plan_revision", scene_plan.get("revision")),
    )
    for field, expected in expected_links:
        if plan.get(field) != expected:
            issues.append(f"{field} does not match current artifact")
    duration_us = plan.get("duration_us")
    if (
        isinstance(duration_us, bool) or not isinstance(duration_us, int)
        or duration_us != script.get("target_duration_us")
        or duration_us != scene_plan.get("target_duration_us")
    ):
        issues.append("duration_us does not match approved timeline")
    expected_segments = script.get("segments", [])
    timings, timing_issues = _v2_timings(script, plan)
    issues.extend(timing_issues)
    if isinstance(duration_us, int) and timings and timings[-1]["end_us"] > duration_us:
        issues.append("narration exceeds approved timeline")

    assets = plan.get("assets")
    if not isinstance(assets, list) or not assets:
        return issues + ["assets must be a non-empty list"]
    paths, metadata = [], {}
    ids, kinds, segment_assets = set(), {}, {}
    allowed = set(template.get("allowed_licenses", ["CC0", "CC-BY"]))
    for index, asset in enumerate(assets, 1):
        label = f"asset {index}"
        if not isinstance(asset, dict):
            issues.append(f"{label} must be an object")
            continue
        unknown_asset_fields = set(asset) - _ASSET_FIELDS
        if unknown_asset_fields:
            issues.append(f"{label} unknown field: {sorted(unknown_asset_fields)[0]}")
        asset_id, kind, relative = asset.get("asset_id"), asset.get("kind"), asset.get("file")
        if not isinstance(asset_id, str) or not re.fullmatch(r"[a-z][a-z0-9_]{2,63}", asset_id):
            issues.append(f"{label} asset_id is invalid")
        elif asset_id in ids:
            issues.append(f"duplicate asset_id: {asset_id}")
        else:
            ids.add(asset_id)
        if kind not in _AUDIO_KINDS:
            issues.append(f"{label} kind is invalid")
        else:
            kinds.setdefault(kind, []).append(asset)
        try:
            path = job_file(job_dir, relative)
            paths.append(path)
            metadata[path] = asset
        except ValueError:
            issues.append(f"{label} asset outside job")
            continue
        digest = asset.get("sha256")
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            issues.append(f"{label} sha256 must be 64 lowercase hex characters")
        declared_duration = asset.get("duration_us")
        if isinstance(declared_duration, bool) or not isinstance(declared_duration, int) or declared_duration < 0:
            issues.append(f"{label} duration_us is invalid")
        if kind not in {"caption", "word_timings"}:
            for field in ("loudness_lufs", "true_peak_db"):
                value = asset.get(field)
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
                    issues.append(f"{label} {field} is invalid")
            try:
                measured_duration_us = _measured_audio_duration_us(path)
                if (
                    isinstance(declared_duration, int) and not isinstance(declared_duration, bool)
                    and abs(measured_duration_us - declared_duration) > _DURATION_TOLERANCE_US
                ):
                    issues.append(
                        f"{label} measured duration differs by more than {_DURATION_TOLERANCE_US} us"
                    )
            except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, subprocess.SubprocessError):
                issues.append(f"{label} audio duration is unreadable")
        if kind == "voice_segment":
            segment_id = asset.get("segment_id")
            if segment_id in segment_assets:
                issues.append(f"duplicate voice segment asset: {segment_id}")
            segment_assets[segment_id] = asset
        if kind == "music":
            if asset.get("licensed") is not True or asset.get("license") not in allowed:
                issues.append(f"{label} music license is not allowed")
            provenance_fields = ("source", "source_page", "license", "license_url", "title", "author")
            attribution_ok = "attribution" in asset and (
                asset["attribution"] is None or isinstance(asset["attribution"], str)
            )
            if not all(isinstance(asset.get(field), str) and asset[field].strip() for field in provenance_fields) or not attribution_ok:
                issues.append(f"{label} music provenance is incomplete")
            if asset.get("source") == "external":
                if not isinstance(asset.get("instrumental"), bool):
                    issues.append(f"{label} external music instrumental provenance is incomplete")
                external_fields = ("direct_download_url", "retrieved_at")
                if not all(isinstance(asset.get(field), str) and asset[field].strip() for field in external_fields):
                    issues.append(f"{label} external music provenance is incomplete")
                else:
                    try:
                        datetime.fromisoformat(asset["retrieved_at"].replace("Z", "+00:00"))
                    except ValueError:
                        issues.append(f"{label} external music provenance is incomplete")
            if template.get("instrumental_required") is True and asset.get("instrumental") is not True:
                issues.append(f"{label} instrumental music is required")
    try:
        build_asset_manifest(job_dir, paths, metadata=metadata)
    except ValueError as error:
        issues.append(str(error))
    if len(kinds.get("voice", [])) != 1:
        issues.append("exactly one voice asset is required")
    elif timings and kinds["voice"][0].get("duration_us") != (
        duration_us if plan.get("version") == "1.1" else timings[-1]["end_us"]
    ):
        issues.append("voice duration does not match timings")
    if len(kinds.get("caption", [])) != 1:
        issues.append("exactly one caption asset is required")
    elif timings:
        try:
            caption = job_file(job_dir, kinds["caption"][0]["file"])
            if caption.read_text(encoding="utf-8") != render_srt(timings):
                issues.append("captions do not match timings")
        except (OSError, UnicodeError, ValueError):
            issues.append("caption asset is unreadable")
    expected_by_id = {item.get("segment_id"): item for item in expected_segments}
    if set(segment_assets) != set(expected_by_id):
        issues.append("voice segment assets do not match script")
    else:
        duration_by_id = {item["segment_id"]: item["duration_us"] for item in plan.get("segments", []) if isinstance(item, dict) and isinstance(item.get("duration_us"), int) and not isinstance(item.get("duration_us"), bool)}
        for segment_id, asset in segment_assets.items():
            if asset.get("duration_us") != duration_by_id.get(segment_id):
                issues.append(f"voice segment duration does not match: {segment_id}")
    if template.get("music_required") is True and not kinds.get("music"):
        issues.append("music is required but no music asset exists")
    tts = template.get("tts")
    if not isinstance(tts, dict) or not all(key in tts for key in ("command", "model", "voice", "language", "speed")):
        issues.append("audio template TTS lock is incomplete")
    elif not isinstance(tts.get("command"), list) or not tts["command"] or not all(isinstance(item, str) and item for item in tts["command"]):
        issues.append("audio template TTS command is invalid")
    elif plan.get("version") == "1.1" and plan.get("tts") != {
        key: tts[key] for key in ("command", "model", "voice", "language", "speed")
    }:
        issues.append("selected TTS facts do not match audio template")
    words = kinds.get("word_timings", [])
    if plan.get("version") == "1.1":
        if len(words) != 1:
            issues.append("exactly one word timings asset is required")
        elif len(kinds.get("voice", [])) == 1 and timings:
            try:
                word_document = json.loads(job_file(job_dir, words[0]["file"]).read_text(encoding="utf-8"))
                issues.extend(_formal_word_timing_errors(
                    word_document, script, timings, .50, kinds["voice"][0]["sha256"],
                    sha256_path(job_file(job_dir, "artifacts/03_script/script.json")),
                    script["language"],
                ))
            except (OSError, ValueError, json.JSONDecodeError):
                issues.append("word timings asset is unreadable")
        issues.extend(_approved_voice_issues(job_dir, plan, kinds))
    return issues


def _publish_audio_tree(staging: Path, destination: Path) -> None:
    backup = destination.with_name(destination.name + ".backup")
    if backup.exists():
        shutil.rmtree(backup)
    if destination.exists():
        destination.replace(backup)
    try:
        staging.replace(destination)
    except Exception:
        if backup.exists():
            backup.replace(destination)
        raise
    if backup.exists():
        shutil.rmtree(backup)


def run_audio_stage(job_dir: Path) -> dict:
    """Publish a validated, job-local Stage 5 candidate and Gate 4 evidence."""
    job_dir = Path(job_dir)
    if not approval_is_current(job_dir, "gate_03"):
        raise ValueError("gate_03 approval is not current")
    job, script, scene_plan, template, template_path = _v2_audio_inputs(job_dir)
    candidate = _read_v2_object(job_file(job_dir, "inputs/audio_plan.json"), "audio_plan.json")
    issues = validate_audio_plan(job_dir, candidate)
    if issues:
        raise ValueError("; ".join(issues))
    destination = job_file(job_dir, "artifacts/05_assets_audio")
    previous = _read_v2_object(destination / "audio_plan.json", "audio plan artifact") if (destination / "audio_plan.json").is_file() else {}
    revision = int(previous.get("revision", 0)) + 1
    parent = destination.parent
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".audio-stage-", dir=parent) as temporary:
        staging = Path(temporary) / "05_assets_audio"
        assets_dir = staging / "assets"
        schemas_dir = staging / "schemas"
        assets_dir.mkdir(parents=True)
        schemas_dir.mkdir()
        copied, metadata, formal_assets = [], {}, []
        word_timings_asset = None
        for asset in candidate["assets"]:
            source = job_file(job_dir, asset["file"])
            target = assets_dir / f"{asset['asset_id']}{source.suffix.lower()}"
            shutil.copy2(source, target)
            copied.append(target)
            normalized = dict(asset)
            normalized["file"] = f"artifacts/05_assets_audio/{target.relative_to(staging).as_posix()}"
            normalized["sha256"] = sha256_path(target)
            metadata[target] = normalized
            formal_assets.append(normalized)
            if asset["kind"] == "word_timings":
                word_timings_asset = target
        if candidate.get("version") == "1.1" and word_timings_asset is None:
            raise ValueError("formal word timings asset is missing")
        timings, timing_issues = _v2_timings(script, candidate)
        if timing_issues:
            raise ValueError("; ".join(timing_issues))
        timing_document = {
            "version": "2.0", "duration_us": candidate["duration_us"],
            "segments": [
                {key: item[key] for key in ("segment_id", "start_us", "end_us", "duration_us", "text")}
                for item in timings
            ],
        }
        plan_artifact = {
            "schema_version": "1.0.0", "artifact_id": "audio_plan", "job_id": job["job_id"],
            "revision": revision, "generated_at": utc_now(),
            "produced_by": {"stage": "05_assets_audio", "module": "tiktok-audio-builder", "version": "2.0.0"},
            "input_refs": [
                {"ref_type": "artifact", "ref_id": "script", "revision": script["revision"]},
                {"ref_type": "artifact", "ref_id": "scene_plan", "revision": scene_plan["revision"]},
                {"ref_type": "template", "ref_id": template_path.relative_to(job_dir.resolve()).as_posix()},
            ],
            "extensions": {}, **{key: value for key, value in candidate.items() if key != "assets"},
            "tts": {key: template["tts"][key] for key in ("command", "model", "voice", "language", "speed")},
            "assets": formal_assets,
        }
        raw_manifest = build_asset_manifest(staging, copied, metadata=metadata)
        for item in raw_manifest["assets"]:
            item["file"] = f"artifacts/05_assets_audio/{item['file']}"
        manifest_artifact = {
            "schema_version": "1.0.0", "artifact_id": "asset_manifest", "job_id": job["job_id"],
            "revision": revision, "generated_at": utc_now(),
            "produced_by": {"stage": "05_assets_audio", "module": "tiktok-audio-builder", "version": "2.0.0"},
            "input_refs": [{"ref_type": "artifact", "ref_id": "audio_plan", "revision": revision}],
            "extensions": {}, **raw_manifest,
        }
        documents = {
            "audio_plan.json": (plan_artifact, "audio-plan.schema.json"),
            "timings.json": (timing_document, "timings-v2.schema.json"),
            "asset_manifest.json": (manifest_artifact, "asset-manifest.schema.json"),
        }
        schema_root = Path(__file__).resolve().parents[3] / "schemas"
        for name, (payload, schema_name) in documents.items():
            schema = _read_v2_object(schema_root / schema_name, schema_name)
            if not schema_matches(payload, schema):
                raise ValueError(f"schema validation failed: {schema_name}")
            atomic_write_json(schemas_dir / schema_name, schema)
            atomic_write_json(staging / name, payload)
        word_schema_name = "word-timings.schema.json"
        atomic_write_json(
            schemas_dir / word_schema_name,
            _read_v2_object(schema_root / word_schema_name, word_schema_name),
        )
        _publish_audio_tree(staging, destination)

    outputs, evidence = [], []
    schema_by_name = {name: schema for name, (_, schema) in documents.items()}
    for path in sorted(candidate_path for candidate_path in destination.rglob("*") if candidate_path.is_file() and "schemas" not in candidate_path.parts):
        relative = path.relative_to(job_dir.resolve()).as_posix()
        output = {"artifact_id": path.stem, "revision": revision, "path": relative, "sha256": sha256_path(path)}
        outputs.append(output)
        item = {"path": relative, "sha256": output["sha256"], "media": "passed" if path.suffix.lower() in {".wav", ".mp3", ".m4a"} else "not_applicable"}
        schema_name = schema_by_name.get(path.name)
        if path.name.startswith("word_timings_") and path.suffix.lower() == ".json":
            schema_name = word_schema_name
        if schema_name:
            schema_path = destination / "schemas" / schema_name
            item.update(schema_path=schema_path.relative_to(job_dir.resolve()).as_posix(), schema_sha256=sha256_path(schema_path))
        evidence.append(item)
    report_path = job_file(job_dir, "reviews/gate_04/05_assets_audio.validation.json")
    atomic_write_json(report_path, {"stage_id": "05_assets_audio", "status": "passed", "outputs": evidence})
    return {
        "status": "completed", "outputs": outputs,
        "validation": {"status": "passed", "report_path": "reviews/gate_04/05_assets_audio.validation.json", "report_sha256": sha256_path(report_path)},
    }


def _duration(path: Path, runner) -> float:
    result = runner(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return float(json.loads(result.stdout)["format"]["duration"])


def _loudnorm_metrics(result, fields: tuple[str, ...]) -> dict:
    output = "\n".join(
        value for value in (
            getattr(result, "stdout", ""), getattr(result, "stderr", ""),
        ) if isinstance(value, str)
    )
    start, end = output.find("{"), output.rfind("}")
    try:
        payload = json.loads(output[start:end + 1])
        metrics = {field: float(payload[field]) for field in fields}
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise ValueError("invalid loudnorm metrics") from error
    if not all(isfinite(value) for value in metrics.values()):
        raise ValueError("invalid loudnorm metrics")
    return metrics


def _normalize_voice_loudness(path: Path, runner) -> dict:
    analysis = runner(
        [
            "ffmpeg", "-y", "-i", str(path), "-af",
            "loudnorm=I=-16:"
            f"TP={_LOUDNESS_NORMALIZATION_TRUE_PEAK_DB}:"
            "LRA=7:print_format=json",
            "-f", "null", "-",
        ],
        check=True, capture_output=True, text=True,
    )
    measured = _loudnorm_metrics(
        analysis, ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset"),
    )
    normalized = path.with_name(".voice-normalized.wav")
    final = runner(
        [
            "ffmpeg", "-y", "-i", str(path), "-af",
            "loudnorm=I=-16:"
            f"TP={_LOUDNESS_NORMALIZATION_TRUE_PEAK_DB}:LRA=7:"
            f"measured_I={measured['input_i']}:measured_TP={measured['input_tp']}:"
            f"measured_LRA={measured['input_lra']}:"
            f"measured_thresh={measured['input_thresh']}:"
            f"offset={measured['target_offset']}:linear=true:print_format=json",
            "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(normalized),
        ],
        check=True, capture_output=True, text=True,
    )
    level = _loudnorm_metrics(final, ("output_i", "output_tp"))
    if (
        abs(level["output_i"] - _LOUDNESS_TARGET_LUFS) > 1.0
        or level["output_tp"] > _LOUDNESS_TRUE_PEAK_DB
    ):
        raise ValueError("normalized voice loudness is outside target")
    normalized.replace(path)
    return {"integrated_lufs": level["output_i"], "true_peak_db": level["output_tp"]}


def _measure_voice_loudness(path: Path, runner) -> dict:
    result = runner(
        [
            "ffmpeg", "-y", "-i", str(path), "-af",
            "loudnorm=I=-16:TP=-1:LRA=7:print_format=json", "-f", "null", "-",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    level = _loudnorm_metrics(result, ("input_i", "input_tp"))
    return {
        "integrated_lufs": level["input_i"],
        "true_peak_db": level["input_tp"],
    }


def _voice_reference_path() -> Path:
    return Path(__file__).resolve().parents[1] / "references" / "voice_reference.json"


def _load_voice_references(reference_path: Path) -> dict:
    references = json.loads(reference_path.read_text(encoding="utf-8"))
    schema = json.loads(
        (Path(__file__).resolve().parents[3] / "schemas/voice-reference.schema.json")
        .read_text(encoding="utf-8")
    )
    if not schema_matches(references, schema):
        raise ValueError("voice reference does not match schema")
    preset_ids = [item["preset_id"] for item in references["presets"]]
    if len(preset_ids) != len(set(preset_ids)):
        raise ValueError("voice reference preset_id must be unique")
    return references


def _spoken_words(text: str) -> list[str]:
    return re.findall(
        r"[^\W_]+(?:[-'’][^\W_]+)*", unicodedata.normalize("NFC", text),
    )


def _normalized_word(value: str) -> str:
    return "".join(
        character
        for character in unicodedata.normalize("NFC", value.casefold())
        if character.isalnum()
    )


def _word_review_metadata(
    text: str, confidence: float, minimum_confidence: float, language: str,
) -> tuple[str, str | None]:
    normalized = _normalized_word(text)
    if normalized == "gypsophila":
        return "manual_review_required", "gypsophila_pronunciation"
    if confidence >= minimum_confidence:
        return "passed", None
    if (
        isinstance(language, str)
        and language.casefold().split("-", 1)[0] == "es"
        and normalized in {"y", "en", "de", "con"}
    ):
        return "manual_review_required", "es_short_function_word_low_confidence"
    raise ValueError("WhisperX word confidence below minimum")


def _minimum_word_confidence(alignment: dict) -> float:
    value = (
        alignment.get("min_word_confidence")
        if isinstance(alignment, dict) else None
    )
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
        or not 0.50 <= value <= 1
    ):
        raise ValueError("alignment.min_word_confidence is invalid")
    return float(value)


def _alignment_fingerprint(settings: dict):
    alignment = settings.get("alignment")
    if alignment is None:
        return None
    minimum_confidence = _minimum_word_confidence(alignment)
    try:
        command = alignment["command"]
        return {
            "command": command,
            "language": alignment["language"],
            "min_word_confidence": minimum_confidence,
            "wrapper_sha256": sha256_file(Path(command[-1])),
        }
    except (KeyError, IndexError, OSError, TypeError) as error:
        raise RuntimeError("WhisperX alignment failed") from error


def _delivery_record(
    script: dict, settings: dict, references: dict, reference_path: Path,
) -> dict:
    preset_id = settings["delivery_reference"]
    preset = next(item for item in references["presets"] if item["preset_id"] == preset_id)
    word_count = sum(len(_spoken_words(item["text"])) for item in script["segments"])
    target_duration_us = round(float(script["target_duration"]) * 1_000_000)
    return {
        "preset_id": preset_id,
        "voice_reference_sha256": sha256_file(reference_path),
        "script_word_count": word_count,
        "target_duration_us": target_duration_us,
        "required_timeline_wpm": round(word_count * 60_000_000 / target_duration_us, 1),
        "reference_wpm_min": preset["reference_wpm_min"],
        "reference_wpm_max": preset["reference_wpm_max"],
        "inter_pause_min_ms": preset["inter_pause_min_ms"],
        "inter_pause_max_ms": preset["inter_pause_max_ms"],
        "speed_min": float(settings.get("speed_min", 0.85)),
        "speed_max": float(settings.get("speed_max", 1.20)),
    }


def _approved_segment_slots(script: dict) -> list[int]:
    slots = []
    for segment in script["segments"]:
        duration = segment.get("target_duration")
        if (
            isinstance(duration, bool)
            or not isinstance(duration, (int, float))
            or not isfinite(duration)
            or duration <= 0
        ):
            raise ValueError("approved segment duration must be positive")
        slots.append(round(duration * 1_000_000))
    approved_duration_us = round(float(script["target_duration"]) * 1_000_000)
    if sum(slots) != approved_duration_us:
        raise ValueError(
            "approved segment durations must exactly match approved duration"
        )
    return slots


def _delivery_policy(script: dict, settings: dict) -> dict:
    duration = script.get("target_duration")
    if (
        isinstance(duration, bool)
        or not isinstance(duration, (int, float))
        or not isfinite(duration)
        or duration <= 0
    ):
        raise ValueError("approved duration must be positive")
    approved_us = round(duration * 1_000_000)
    raw = settings.get("delivery")
    if raw is None:
        raw = {}
    elif not isinstance(raw, dict):
        raise ValueError("delivery must be an object")
    policy = raw.get("slot_policy", "fixed")
    if policy not in {"fixed", "adaptive_total"}:
        raise ValueError("delivery slot_policy is invalid")
    if policy == "fixed":
        return {
            "slot_policy": "fixed",
            "target_duration_us": approved_us,
            "pause_profile": None,
            "inter_pause_us": None,
            "target_tail_us": None,
        }
    target_us = raw.get("target_duration_us")
    if (
        isinstance(target_us, bool)
        or not isinstance(target_us, int)
        or target_us != approved_us
    ):
        raise ValueError("delivery target_duration_us must match approved duration")
    profile = raw.get("pause_profile")
    if profile not in _PAUSE_PROFILES:
        raise ValueError("delivery pause_profile is invalid")
    inter, tail = _PAUSE_PROFILES[profile]
    if len(inter) != len(script["segments"]) - 1:
        raise ValueError("delivery pause profile does not match segment count")
    if sum(inter) + tail > target_us * 8 // 100:
        raise ValueError("delivery pause profile exceeds configured limit")
    return {
        "slot_policy": policy,
        "target_duration_us": target_us,
        "pause_profile": profile,
        "inter_pause_us": list(inter),
        "target_tail_us": tail,
    }


def _adaptive_delivery_plan(
    measured_us: list[int], current_speed: float, speed_min: float,
    speed_max: float, policy: dict, attempt: int,
) -> dict:
    if not isinstance(measured_us, list) or len(measured_us) != 5:
        raise ValueError("adaptive duration count does not match segments")
    if any(
        isinstance(value, bool) or not isinstance(value, int) or value <= 0
        for value in measured_us
    ):
        raise ValueError("adaptive segment duration must be positive")
    if (
        isinstance(current_speed, bool)
        or not isinstance(current_speed, (int, float))
        or not isfinite(current_speed)
    ):
        raise ValueError("adaptive current speed is invalid")
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
        for value in (speed_min, speed_max)
    ) or not 0.85 <= speed_min <= speed_max <= 1.20:
        raise ValueError("adaptive speed bounds are invalid")
    if not speed_min <= current_speed <= speed_max:
        raise ValueError("adaptive current speed is outside configured bounds")
    if (
        isinstance(attempt, bool)
        or not isinstance(attempt, int)
        or not 1 <= attempt <= 3
    ):
        raise ValueError("adaptive attempt is invalid")
    if not isinstance(policy, dict):
        raise ValueError("adaptive delivery policy is invalid")
    if policy.get("slot_policy") != "adaptive_total":
        raise ValueError("adaptive delivery policy is invalid")
    target_us = validate_multi_voice_duration(policy.get("target_duration_us"))
    profile = policy.get("pause_profile")
    inter = policy.get("inter_pause_us")
    tail = policy.get("target_tail_us")
    expected = _PAUSE_PROFILES.get(profile) if isinstance(profile, str) else None
    if (
        expected is None
        or not isinstance(inter, list)
        or any(
            isinstance(value, bool) or not isinstance(value, int) or value <= 0
            for value in inter
        )
        or inter != list(expected[0])
        or isinstance(tail, bool)
        or not isinstance(tail, int)
        or tail != expected[1]
    ):
        raise ValueError("adaptive pause profile is invalid")
    if sum(inter) + tail > target_us * 8 // 100:
        raise ValueError("adaptive pause budget exceeds configured limit")

    remaining_us = target_us - sum(measured_us) - sum(inter)
    if 0 <= remaining_us <= 500_000:
        padding = [*inter, remaining_us]
        if sum(padding) > target_us * 8 // 100:
            raise ValueError("adaptive pause budget exceeds configured limit")
        return {
            "accepted": True,
            "next_speed": None,
            "segment_padding_us": padding,
            "slot_durations_us": [
                speech + pause for speech, pause in zip(measured_us, padding)
            ],
        }

    speech_budget_us = target_us - sum(inter) - tail
    next_speed = round(current_speed * sum(measured_us) / speech_budget_us, 4)

    def density_failure(code: str, action: str, message: str) -> ValueError:
        error = ValueError(message)
        error.failure = {
            "failure_code": code,
            "measured_speech_us": sum(measured_us),
            "speech_budget_us": speech_budget_us,
            "required_speed": next_speed,
            "speed_min": speed_min,
            "speed_max": speed_max,
            "target_duration_us": target_us,
            "suggested_action": action,
        }
        return error

    if not speed_min <= next_speed <= speed_max:
        raise density_failure(
            "script_density_too_low" if next_speed < speed_min else "script_density_too_high",
            "reopen_gate_02",
            "adaptive speed correction is outside configured bounds",
        )
    if attempt >= 3 or next_speed == current_speed:
        raise density_failure(
            "adaptive_retry_exhausted",
            "reopen_gate_03",
            "adaptive narration does not fit after 2 speed corrections",
        )
    return {
        "accepted": False,
        "next_speed": next_speed,
        "segment_padding_us": None,
        "slot_durations_us": None,
    }


def _delivery_timing_input_errors(policy: dict, actual: list[dict]) -> list[str]:
    inter_pause_us = policy.get("inter_pause_us") if isinstance(policy, dict) else None
    target_duration_us = (
        policy.get("target_duration_us") if isinstance(policy, dict) else None
    )
    if (
        not isinstance(inter_pause_us, list)
        or any(
            isinstance(value, bool) or not isinstance(value, int)
            for value in inter_pause_us
        )
        or isinstance(target_duration_us, bool)
        or not isinstance(target_duration_us, int)
    ):
        return ["adaptive delivery policy is invalid"]
    if not isinstance(actual, list):
        return ["adaptive timing segments must be a list"]
    errors = []
    if len(actual) != len(inter_pause_us) + 1:
        errors.append("timing segment count does not match delivery policy")
    for index, item in enumerate(actual, 1):
        if not isinstance(item, dict):
            errors.append(f"timing segment is not an object: {index}")
            continue
        segment_id = item.get("segment_id", f"segment {index}")
        start_us = item.get("start_us")
        end_us = item.get("end_us")
        for field, value in (("start_us", start_us), ("end_us", end_us)):
            if isinstance(value, bool) or not isinstance(value, int):
                errors.append(f"timing {field} is invalid: {segment_id}")
        if (
            isinstance(start_us, int)
            and not isinstance(start_us, bool)
            and isinstance(end_us, int)
            and not isinstance(end_us, bool)
            and start_us >= end_us
        ):
            errors.append(f"timing microsecond range is invalid: {segment_id}")
    return errors


def _delivery_timing_errors(policy: dict, actual: list[dict]) -> list[str]:
    if not isinstance(policy, dict) or policy.get("slot_policy") not in {
        "fixed", "adaptive_total",
    }:
        return ["delivery slot_policy is invalid"]
    if policy["slot_policy"] == "fixed":
        return []
    errors = _delivery_timing_input_errors(policy, actual)
    if errors:
        return errors
    if actual[0].get("start_us") != 0:
        errors.append("adaptive timing first segment must start at 0")
    for index in range(1, len(actual)):
        segment_id = actual[index].get("segment_id")
        expected_start_us = (
            actual[index - 1].get("end_us", -1)
            + policy["inter_pause_us"][index - 1]
        )
        if actual[index].get("start_us") != expected_start_us:
            errors.append(
                "adaptive timing gap does not match pause profile: "
                f"{segment_id}"
            )
    tail_us = policy["target_duration_us"] - actual[-1].get("end_us", -1)
    if not 0 <= tail_us <= 500_000:
        errors.append("adaptive tail is outside configured range")
    if sum(policy["inter_pause_us"]) + tail_us > policy["target_duration_us"] * 8 // 100:
        errors.append("adaptive pause budget exceeds configured limit")
    return errors


def _narration_fingerprint(
    script: dict, settings: dict, reference_path: Path,
    script_sha256=None,
) -> str:
    payload = {
        "algorithm_version": _NARRATION_ALGORITHM_VERSION,
        "script": script,
        "script_sha256": script_sha256,
        "tts": {
            key: settings["tts"].get(key)
            for key in ("command", "model", "voice", "language", "speed")
        },
        "delivery_reference": settings["delivery_reference"],
        "voice_reference_sha256": sha256_file(reference_path),
        "speed_min": float(settings.get("speed_min", 0.85)),
        "speed_max": float(settings.get("speed_max", 1.20)),
        "alignment": _alignment_fingerprint(settings),
        "delivery_policy": _delivery_policy(script, settings),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _prepared_state_errors(
    state: dict, delivery: dict, policy: dict, settings: dict, segment_count: int,
) -> list[str]:
    errors = []
    tts = settings["tts"]
    actual = state.get("delivery")
    if not isinstance(actual, dict):
        return ["prepared narration state changed"]
    if any(
        type(actual.get(key)) is not type(value) or actual.get(key) != value
        for key, value in delivery.items()
    ):
        errors.append("prepared narration state changed")
    for key, value in (
        ("model", tts.get("model")),
        ("voice", tts.get("voice")),
        ("language", tts.get("language")),
        ("slot_policy", policy["slot_policy"]),
        ("pause_profile", policy["pause_profile"]),
        ("final_duration_us", policy["target_duration_us"]),
    ):
        source = actual if key in {"slot_policy", "pause_profile", "final_duration_us"} else state
        if type(source.get(key)) is not type(value) or source.get(key) != value:
            errors.append("prepared narration state changed")
    attempts = actual.get("attempts")
    speed = actual.get("resolved_speed")
    if (
        type(attempts) is not int
        or not 1 <= attempts <= 3
        or type(speed) is not float
        or not isfinite(speed)
        or not delivery["speed_min"] <= speed <= delivery["speed_max"]
    ):
        errors.append("prepared narration state changed")
    if any(
        type(actual.get(key)) is not expected
        or not isfinite(actual[key])
        or actual[key] <= 0
        for key, expected in (
            ("measured_speech_duration_us", int),
            ("measured_articulation_wpm", float),
        )
    ):
        errors.append("prepared narration state changed")
    if errors:
        return errors
    for key, minimum in (("resolved_pause_us", 0), ("resolved_tail_us", 0)):
        value = actual.get(key)
        if type(value) is not int or value < minimum:
            errors.append("prepared narration state changed")
    slots = actual.get("slot_durations_us")
    padding = actual.get("segment_padding_us")
    if not (
        type(slots) is list
        and type(padding) is list
        and len(slots) == len(padding) == segment_count
        and all(
            type(value) is int and value > 0
            for value in slots
        )
        and all(
            type(value) is int and value >= 0
            for value in padding
        )
        and sum(slots) == policy["target_duration_us"]
    ):
        errors.append("prepared narration state changed")
        return errors
    expected_reference_fit = (
        delivery["reference_wpm_min"]
        <= delivery["script_word_count"] * 60_000_000
        / actual["measured_speech_duration_us"]
        <= delivery["reference_wpm_max"]
        and (
            not padding[:-1]
            or all(
                delivery["inter_pause_min_ms"] * 1000
                <= value
                <= delivery["inter_pause_max_ms"] * 1000
                for value in padding[:-1]
            )
        )
    )
    if type(actual.get("reference_fit")) is not bool or actual["reference_fit"] is not expected_reference_fit:
        errors.append("prepared narration state changed")
    return errors


def _strict_word_timings(
    script: dict, timings: list, aligned: dict, minimum_confidence: float,
    language: str,
) -> list[dict]:
    if (
        not isinstance(aligned, dict)
        or set(aligned) != {"words"}
        or not isinstance(aligned["words"], list)
    ):
        raise ValueError("invalid WhisperX output")
    expected = [
        (word, timing)
        for segment, timing in zip(script["segments"], timings)
        for word in _spoken_words(segment["text"])
    ]
    words = aligned["words"]
    if any(
        not isinstance(word, dict)
        or set(word) != {"word", "start", "end", "score"}
        or not isinstance(word.get("word"), str)
        or any(
            isinstance(word.get(field), bool)
            or not isinstance(word.get(field), (int, float))
            or not isfinite(word[field])
            for field in ("start", "end", "score")
        )
        for word in words
    ):
        raise ValueError("invalid WhisperX word")
    if len(words) != len(expected):
        raise ValueError("WhisperX word count does not match approved script")
    if [
        _normalized_word(word["word"])
        for word in words
    ] != [_normalized_word(word) for word, _ in expected]:
        raise ValueError("WhisperX word order does not match approved script")
    if (
        isinstance(minimum_confidence, bool)
        or not isinstance(minimum_confidence, (int, float))
        or not isfinite(minimum_confidence)
        or not 0.50 <= minimum_confidence <= 1
    ):
        raise ValueError("invalid minimum word confidence")

    result = []
    previous_end_us = 0
    for word_index, (raw, (text, timing)) in enumerate(zip(words, expected)):
        start, end, confidence = raw["start"], raw["end"], raw["score"]
        start_us = round(start * 1_000_000)
        end_us = round(end * 1_000_000)
        if not 0 <= confidence <= 1:
            raise ValueError("invalid WhisperX word")
        review_status, review_code = _word_review_metadata(
            text, confidence, minimum_confidence, language,
        )
        if start_us < previous_end_us or start_us >= end_us:
            raise ValueError("WhisperX word timings are not monotonic")
        if start_us < timing["start_us"] or end_us > timing["end_us"]:
            raise ValueError("WhisperX word is outside approved segment")
        result.append({
            "word_index": word_index,
            "segment_id": timing["segment_id"],
            "text": text,
            "start_us": start_us,
            "end_us": end_us,
            "confidence": confidence,
            "review_status": review_status,
            "review_code": review_code,
        })
        previous_end_us = end_us
    return result


def _formal_word_timing_errors(
    document: dict, script: dict, timings: list, minimum_confidence: float,
    audio_sha256: str, script_sha256: str, language: str,
) -> list[str]:
    schema = json.loads(
        (Path(__file__).resolve().parents[3] / "schemas/word-timings.schema.json")
        .read_text(encoding="utf-8")
    )
    if not schema_matches(document, schema):
        return ["invalid formal word timings"]

    errors = []
    expected = [
        (word, timing)
        for segment, timing in zip(script["segments"], timings)
        for word in _spoken_words(segment["text"])
    ]
    words = document["words"]
    if len(words) != len(expected):
        errors.append("word timing count does not match approved script")
    if len(words) == len(expected) and [
        _normalized_word(word["text"]) for word in words
    ] != [_normalized_word(word) for word, _ in expected]:
        errors.append("word timing text/order does not match approved script")
    if [word["word_index"] for word in words] != list(range(len(words))):
        errors.append("word timing indices are not continuous")
    if document["version"] == "1.0":
        if any(word["confidence"] < minimum_confidence for word in words):
            errors.append("word timing confidence below minimum")
    else:
        review_mismatch = False
        low_confidence = False
        for word in words:
            try:
                review_status, review_code = _word_review_metadata(
                    word["text"], word["confidence"], minimum_confidence, language,
                )
            except ValueError:
                low_confidence = True
                continue
            if (
                word["review_status"] != review_status
                or word["review_code"] != review_code
            ):
                review_mismatch = True
        if low_confidence:
            errors.append("word timing confidence below minimum")
        if review_mismatch:
            errors.append("word timing review metadata mismatch")
    if any(
        word["start_us"] >= word["end_us"]
        or (index and word["start_us"] < words[index - 1]["end_us"])
        for index, word in enumerate(words)
    ):
        errors.append("word timings are not monotonic")
    if len(words) == len(expected) and any(
        word["segment_id"] != timing["segment_id"]
        or word["start_us"] < timing["start_us"]
        or word["end_us"] > timing["end_us"]
        for word, (_, timing) in zip(words, expected)
    ):
        errors.append("word timing outside approved segment")
    if document["audio_sha256"] != audio_sha256:
        errors.append("word timings audio hash mismatch")
    if document["script_sha256"] != script_sha256:
        errors.append("word timings script hash mismatch")
    if document["language"] != language:
        errors.append("word timings language mismatch")
    return errors


def _preserve_failed_prepare(
    audio_dir: Path,
    staging: Path,
    stage: str,
    reason: str,
    fingerprint: str,
    script_path: Path,
) -> None:
    root = audio_dir / "failed_prepares"
    root.mkdir(exist_ok=True)
    destination = Path(tempfile.mkdtemp(prefix="prepare-", dir=root))
    destination.rmdir()
    staging.replace(destination)
    voice_path = destination / "voice.wav"
    _write_text(
        destination / "error.json",
        json.dumps(
            {
                "stage": stage,
                "reason": reason,
                "fingerprint": fingerprint,
                "script_path": str(script_path),
                "script_sha256": sha256_file(script_path),
                "voice_path": str(voice_path),
                "voice_sha256": sha256_file(voice_path),
            },
            indent=2,
        )
        + "\n",
    )


def prepare_audio(
    job_dir: Path,
    music_library=None,
    runner=subprocess.run,
    binary_check=require_binary,
) -> dict:
    job_dir = job_dir.resolve()
    audio_dir = job_dir / "audio"
    script_path = job_dir / "scripts" / "script.json"
    settings_path = job_dir / "templates" / "audio.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    current_script_sha256 = sha256_file(script_path)
    if script.get("approved") is not True:
        raise ValueError("script is not approved")
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    policy = _delivery_policy(script, settings)
    approved_slots_us = (
        _approved_segment_slots(script)
        if policy["slot_policy"] == "fixed" else None
    )
    reference_path = _voice_reference_path()
    references = _load_voice_references(reference_path)
    delivery = _delivery_record(script, settings, references, reference_path)
    fingerprint = _narration_fingerprint(
        script, settings, reference_path, current_script_sha256,
    )
    prepared_dir = audio_dir / "prepared"
    state_path = prepared_dir / "state.json"
    state = (
        json.loads(state_path.read_text(encoding="utf-8"))
        if state_path.is_file()
        else {}
    )
    prepared_sha256 = state.get("prepared_sha256", {})
    expected_prepared = {
        "voice.wav",
        "timings.json",
        "captions.srt",
        *(f"segments/{item['segment_id']}.wav" for item in script["segments"]),
    }
    if settings.get("alignment") is not None:
        expected_prepared.add("word_timings.json")
    cached = (
        state.get("fingerprint") == fingerprint
        and state.get("script_sha256") == current_script_sha256
        and not _prepared_state_errors(
            state, delivery, policy, settings, len(script["segments"]),
        )
        and {"integrated_lufs", "true_peak_db"}.issubset(state.get("level", {}))
        and state.get("voice_sha256") == prepared_sha256.get("voice.wav")
        and set(prepared_sha256) == expected_prepared
        and all(
            (prepared_dir / name).is_file()
            and sha256_file(prepared_dir / name) == digest
            for name, digest in prepared_sha256.items()
        )
    )

    binary_check("ffprobe")
    if not cached:
        command = settings["tts"]["command"]
        binary_check(command[0])
        binary_check("ffmpeg")
        with tempfile.TemporaryDirectory(
            prefix=".audio-prepare-",
            dir=audio_dir,
        ) as temp:
            staging = Path(temp) / "prepared"
            preset = next(
                item for item in references["presets"]
                if item["preset_id"] == delivery["preset_id"]
            )
            speed_min = delivery["speed_min"]
            speed_max = delivery["speed_max"]
            current_speed = float(settings["tts"].get("speed", 1.0))
            if speed_min <= 0 or speed_min > speed_max:
                raise ValueError("configured speed bounds are invalid")
            if not speed_min <= current_speed <= speed_max:
                raise ValueError("configured TTS speed is outside configured bounds")
            durations = []
            normalized = []
            slot_durations_us = None
            for attempts in range(1, 4):
                attempt = staging / f".attempt-{attempts}"
                segments_dir = attempt / "segments"
                segments_dir.mkdir(parents=True)
                attempt_durations = []
                for segment in script["segments"]:
                    generated_dir = attempt / f".{segment['segment_id']}"
                    tts = dict(settings["tts"], speed=current_speed)
                    runner(
                        build_tts_command(
                            command, tts, segment["text"], generated_dir,
                        ),
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    generated = sorted(generated_dir.glob("*.wav"))
                    if not generated:
                        raise RuntimeError(
                            f"TTS produced no WAV for {segment['segment_id']}"
                        )
                    destination = segments_dir / f"{segment['segment_id']}.wav"
                    runner(
                        [
                            "ffmpeg", "-y", "-i", str(generated[0]), "-ac", "1",
                            "-ar", "48000", "-c:a", "pcm_s16le", str(destination),
                        ],
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    attempt_durations.append(_duration(destination, runner))
                measured_us = [round(value * 1_000_000) for value in attempt_durations]
                measured_speech_us = sum(measured_us)
                if policy["slot_policy"] == "fixed":
                    next_speed = max(
                        current_speed * measured / target
                        for measured, target in zip(measured_us, approved_slots_us)
                    )
                    fits_slots = all(
                        measured <= target
                        for measured, target in zip(measured_us, approved_slots_us)
                    )
                    close_to_binding_slot = max(
                        target - measured
                        for measured, target in zip(measured_us, approved_slots_us)
                    ) <= 250_000
                    if fits_slots and (
                        close_to_binding_slot
                        or round(next_speed, 4) == current_speed
                        or (next_speed <= speed_min and current_speed == speed_min)
                        or attempts == 3
                    ):
                        durations = attempt_durations
                        segments_dir.replace(staging / "segments")
                        normalized = [
                            staging / "segments" / f"{segment['segment_id']}.wav"
                            for segment in script["segments"]
                        ]
                        shutil.rmtree(attempt)
                        break
                    if next_speed > speed_max:
                        raise ValueError("speed correction exceeds configured bounds")
                    if attempts == 3:
                        raise ValueError(
                            "narration exceeds approved segment slot after 2 speed corrections"
                        )
                    next_speed = round(min(speed_max, max(speed_min, next_speed)), 4)
                    if next_speed == current_speed:
                        raise ValueError(
                            "narration exceeds approved segment slot after 2 speed corrections"
                        )
                else:
                    plan = _adaptive_delivery_plan(
                        measured_us, current_speed, speed_min, speed_max,
                        policy, attempts,
                    )
                    if plan["accepted"]:
                        durations = attempt_durations
                        segment_padding_us = plan["segment_padding_us"]
                        slot_durations_us = plan["slot_durations_us"]
                        segments_dir.replace(staging / "segments")
                        normalized = [
                            staging / "segments" / f"{segment['segment_id']}.wav"
                            for segment in script["segments"]
                        ]
                        shutil.rmtree(attempt)
                        break
                    next_speed = plan["next_speed"]
                shutil.rmtree(attempt)
                current_speed = next_speed
            else:
                raise RuntimeError("narration generation did not complete")

            if policy["slot_policy"] == "fixed":
                segment_padding_us = [
                    target - measured
                    for measured, target in zip(measured_us, approved_slots_us)
                ]
                if any(padding < 0 for padding in segment_padding_us):
                    raise ValueError(
                        "narration exceeds approved segment slot after 2 speed corrections"
                    )
                slot_durations_us = approved_slots_us
            inter_padding = segment_padding_us[:-1]
            resolved_pause_us = (
                inter_padding[0]
                if inter_padding and len(set(inter_padding)) == 1
                else 0
            )
            resolved_tail_us = segment_padding_us[-1]
            concat_items = []
            for index, path in enumerate(normalized):
                concat_items.append(path)
                padding_us = segment_padding_us[index]
                if padding_us:
                    silence = staging / f".padding-{index:03d}.wav"
                    runner(
                        [
                            "ffmpeg", "-y", "-f", "lavfi", "-i",
                            "anullsrc=r=48000:cl=mono", "-t",
                            str(padding_us / 1_000_000), "-c:a", "pcm_s16le",
                            str(silence),
                        ],
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    concat_items.append(silence)
            concat_file = staging / ".concat.txt"
            concat_file.write_text(
                "".join(f"file '{path}'\n" for path in concat_items),
                encoding="utf-8",
            )
            runner(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(concat_file),
                    "-c:a",
                    "pcm_s16le",
                    str(staging / "voice.wav"),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            level = _normalize_voice_loudness(staging / "voice.wav", runner)
            timings = build_timing_records(
                script,
                durations,
                pause_us=0,
                slot_durations_us=slot_durations_us,
            )
            expected_final_duration_us = sum(slot_durations_us)
            measured_final_duration_us = round(
                _duration(staging / "voice.wav", runner) * 1_000_000
            )
            if policy["slot_policy"] == "adaptive_total":
                if measured_final_duration_us != policy["target_duration_us"]:
                    raise RuntimeError("prepared voice duration does not match approved duration")
            else:
                if (
                    abs(measured_final_duration_us - expected_final_duration_us)
                    > _DURATION_TOLERANCE_US
                ):
                    raise RuntimeError("prepared voice duration does not match timings")
                if (
                    abs(measured_final_duration_us - delivery["target_duration_us"])
                    > _DURATION_TOLERANCE_US
                ):
                    raise RuntimeError("prepared timings do not match approved duration")
            final_duration_us = delivery["target_duration_us"]
            _write_text(
                staging / "timings.json",
                json.dumps(
                    {
                        "version": "1.0",
                        "duration": final_duration_us / 1_000_000,
                        "duration_us": final_duration_us,
                        "segments": timings,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
                + "\n",
            )
            _write_text(staging / "captions.srt", render_srt(timings))
            alignment = settings.get("alignment")
            if alignment is not None:
                alignment_output = staging / ".whisperx.json"
                try:
                    binary_check(alignment["command"][0])
                    runner(
                        alignment["command"] + [
                            "--audio", str(staging / "voice.wav"),
                            "--segments-json", str(staging / "timings.json"),
                            "--language", alignment["language"],
                            "--device", "cpu",
                            "--output", str(alignment_output),
                        ],
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                except (
                    KeyError, OSError, RuntimeError, TypeError,
                    subprocess.SubprocessError,
                ) as error:
                    _preserve_failed_prepare(
                        audio_dir,
                        staging,
                        "alignment_command",
                        "WhisperX alignment failed",
                        fingerprint,
                        script_path,
                    )
                    raise RuntimeError("WhisperX alignment failed") from error
                try:
                    aligned = json.loads(
                        alignment_output.read_text(encoding="utf-8")
                    )
                except (json.JSONDecodeError, OSError, UnicodeError) as error:
                    _preserve_failed_prepare(
                        audio_dir,
                        staging,
                        "alignment_output",
                        "invalid WhisperX output",
                        fingerprint,
                        script_path,
                    )
                    raise ValueError("invalid WhisperX output") from error
                try:
                    word_timings = _strict_word_timings(
                        script, timings, aligned,
                        alignment["min_word_confidence"],
                        alignment["language"],
                    )
                except ValueError as error:
                    _preserve_failed_prepare(
                        audio_dir,
                        staging,
                        "alignment_validation",
                        str(error),
                        fingerprint,
                        script_path,
                    )
                    raise
                _write_text(
                    staging / "word_timings.json",
                    json.dumps(
                        {
                            "version": "1.1",
                            "method": "whisperx",
                            "formal_export_allowed": True,
                            "audio_sha256": sha256_file(staging / "voice.wav"),
                            "script_sha256": current_script_sha256,
                            "language": alignment["language"],
                            "words": word_timings,
                        },
                        indent=2,
                        ensure_ascii=False,
                    )
                    + "\n",
                )
            delivery_state = {
                **delivery,
                "attempts": attempts,
                "resolved_speed": current_speed,
                "measured_speech_duration_us": measured_speech_us,
                "measured_articulation_wpm": round(
                    delivery["script_word_count"] * 60_000_000
                    / measured_speech_us,
                    1,
                ),
                "resolved_pause_us": resolved_pause_us,
                "resolved_tail_us": resolved_tail_us,
                "segment_padding_us": segment_padding_us,
                "slot_policy": policy["slot_policy"],
                "pause_profile": policy["pause_profile"],
                "slot_durations_us": slot_durations_us,
                "reference_fit": (
                    preset["reference_wpm_min"]
                    <= delivery["script_word_count"] * 60_000_000
                    / measured_speech_us
                    <= preset["reference_wpm_max"]
                    and (
                        not inter_padding
                        or all(
                            preset["inter_pause_min_ms"] * 1000
                            <= padding
                            <= preset["inter_pause_max_ms"] * 1000
                            for padding in inter_padding
                        )
                    )
                ),
                "final_duration_us": final_duration_us,
            }
            _write_text(
                staging / "state.json",
                json.dumps(
                    {
                        "version": "1.0",
                        "fingerprint": fingerprint,
                        "script_sha256": current_script_sha256,
                        "durations": durations,
                        "model": settings["tts"]["model"],
                        "voice": settings["tts"]["voice"],
                        "language": settings["tts"]["language"],
                        "level": level,
                        "voice_sha256": sha256_file(staging / "voice.wav"),
                        "delivery": delivery_state,
                        "prepared_sha256": {
                            "voice.wav": sha256_file(staging / "voice.wav"),
                            "timings.json": sha256_file(staging / "timings.json"),
                            "captions.srt": sha256_file(staging / "captions.srt"),
                            **{
                                f"segments/{path.name}": sha256_file(path)
                                for path in normalized
                            },
                            **(
                                {
                                    "word_timings.json": sha256_file(
                                        staging / "word_timings.json"
                                    )
                                }
                                if alignment is not None else {}
                            ),
                        },
                    },
                    indent=2,
                )
                + "\n",
            )
            for path in staging.glob(".*"):
                if path.is_file():
                    path.unlink()
                elif path.is_dir():
                    shutil.rmtree(path)
            backup = audio_dir / ".prepared-backup"
            if backup.exists():
                shutil.rmtree(backup)
            if prepared_dir.exists():
                prepared_dir.replace(backup)
            try:
                staging.replace(prepared_dir)
            except Exception:
                if backup.exists():
                    backup.replace(prepared_dir)
                raise
            if backup.exists():
                shutil.rmtree(backup)
    tracks = []
    rejected = {}
    if music_library:
        library_path = Path(music_library)
        manifest = json.loads(
            (library_path / "music.json").read_text(encoding="utf-8")
        )
        for track in manifest["tracks"]:
            source = library_path / track["file"]
            reasons = []
            if not source.is_file():
                reasons.append("music file missing")
            if (
                not track.get("licensed")
                or track.get("license")
                not in set(settings.get("allowed_licenses", ["CC0", "CC-BY"]))
            ):
                reasons.append("license not allowed")
            if reasons:
                rejected[track["music_id"]] = reasons
                continue
            try:
                measured = _duration(source, runner)
            except (KeyError, OSError, ValueError, subprocess.SubprocessError):
                rejected[track["music_id"]] = ["music file unreadable"]
                continue
            verified = dict(track)
            verified["file"] = str(source.resolve())
            verified["duration"] = measured
            verified.setdefault("source", "library")
            verified["sha256"] = sha256_file(source)
            tracks.append(verified)
    _write_text(
        audio_dir / "music_candidates.json",
        json.dumps(
            {"version": "1.0", "tracks": tracks, "rejected": rejected},
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
    )
    timings = json.loads(
        (prepared_dir / "timings.json").read_text(encoding="utf-8")
    )
    return {
        "cached": cached,
        "fingerprint": fingerprint,
        "duration": timings["duration"],
        "candidates": len(tracks),
    }


def _remove(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()


def _publish_group(staging: Path, destination: Path, names: tuple, replace=None) -> None:
    replace = replace or (lambda source, target: source.replace(target))
    backup = staging.parent / ".audio-backup"
    backup.mkdir()
    moved = []
    try:
        for name in names:
            target = destination / name
            if target.exists():
                replace(target, backup / name)
        for name in names:
            replace(staging / name, destination / name)
            moved.append(name)
    except Exception:
        for name in moved:
            _remove(destination / name)
        for name in names:
            old = backup / name
            if old.exists():
                replace(old, destination / name)
        raise


def build_audio(job_dir: Path) -> dict:
    script_path = job_dir / "scripts" / "script.json"
    settings_path = job_dir / "templates" / "audio.json"
    audio_dir = job_dir / "audio"
    prepared_dir = audio_dir / "prepared"
    selection_path = audio_dir / "music_selection.json"
    candidates_path = audio_dir / "music_candidates.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    current_script_sha256 = sha256_file(script_path)
    if script.get("approved") is not True:
        raise ValueError("script is not approved")
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    if settings.get("alignment") is None:
        raise ValueError("formal word timings require WhisperX alignment")
    minimum_confidence = _minimum_word_confidence(settings["alignment"])
    selection = json.loads(selection_path.read_text(encoding="utf-8"))
    candidates = json.loads(candidates_path.read_text(encoding="utf-8"))
    state = json.loads(
        (prepared_dir / "state.json").read_text(encoding="utf-8")
    )
    reference_path = _voice_reference_path()
    references = _load_voice_references(reference_path)
    policy = _delivery_policy(script, settings)
    delivery_record = _delivery_record(script, settings, references, reference_path)
    if state.get("fingerprint") != _narration_fingerprint(
        script, settings, reference_path, current_script_sha256,
    ) or state.get("script_sha256") != current_script_sha256:
        raise ValueError("prepared narration is stale; run audio prepare")
    prepared_sha256 = state.get("prepared_sha256", {})
    expected_prepared = {
        "voice.wav",
        "timings.json",
        "captions.srt",
        "word_timings.json",
        *(f"segments/{item['segment_id']}.wav" for item in script["segments"]),
    }
    if set(prepared_sha256) != expected_prepared:
        raise RuntimeError("prepared narration state incomplete")
    for name, digest in prepared_sha256.items():
        path = prepared_dir / name
        if not path.is_file() or sha256_file(path) != digest:
            raise RuntimeError(f"prepared narration changed: {name}")
    try:
        word_timings = json.loads(
            (prepared_dir / "word_timings.json").read_text(encoding="utf-8")
        )
    except json.JSONDecodeError as error:
        raise ValueError("invalid formal word timings") from error

    accepted, rejected = eligible_music(
        candidates["tracks"],
        selection["brief"],
        set(settings.get("allowed_licenses", ["CC0", "CC-BY"])),
    )
    rejected = {**candidates.get("rejected", {}), **rejected}
    for track in accepted:
        source = Path(track["file"])
        if not source.is_file() or sha256_file(source) != track.get("sha256"):
            raise RuntimeError(f"music source changed: {track['music_id']}")
    delivery = state.get("delivery", {})
    state_errors = _prepared_state_errors(
        state, delivery_record, policy, settings, len(script["segments"]),
    )
    if state_errors:
        raise RuntimeError(state_errors[0])
    prepared_timings = json.loads(
        (prepared_dir / "timings.json").read_text(encoding="utf-8")
    )
    prepared_durations = [
        (item["end_us"] - item["start_us"]) / 1_000_000
        for item in prepared_timings["segments"]
    ]
    formal = (
        "voice.wav",
        "segments",
        "timings.json",
        "word_timings.json",
        "captions.srt",
        "music_plan.json",
        "audio_report.md",
    )
    with tempfile.TemporaryDirectory(prefix=".audio-build-", dir=audio_dir) as temp:
        staging = Path(temp) / "formal"
        staging.mkdir()
        shutil.copy2(prepared_dir / "voice.wav", staging / "voice.wav")
        shutil.copytree(prepared_dir / "segments", staging / "segments")
        shutil.copy2(
            prepared_dir / "word_timings.json", staging / "word_timings.json",
        )
        result = write_audio_metadata(
            job_dir,
            script,
            prepared_durations,
            0,
            selection["brief"],
            accepted,
            selection.get("rankings", []),
            settings.get("variant_count", 1),
            settings.get("music_required", False),
            output_dir=staging,
            timing_document=prepared_timings,
        )
        staging_timings = json.loads(
            (staging / "timings.json").read_text(encoding="utf-8")
        )
        word_errors = _formal_word_timing_errors(
            word_timings, script, staging_timings["segments"],
            minimum_confidence,
            sha256_file(staging / "voice.wav"), sha256_file(script_path),
            settings["alignment"]["language"],
        )
        if word_errors:
            raise ValueError(word_errors[0])
        report = [
            "# Audio Report",
            "",
            f"- Duration: {result['duration']:.3f}s",
            f"- TTS model: {state.get('model', 'unknown')}",
            f"- TTS voice: {state.get('voice', 'unknown')}",
            f"- Narration fingerprint: {state['fingerprint']}",
            f"- Script SHA-256: {state['script_sha256']}",
            "- Word timings: method=whisperx",
            f"- Word count: {len(word_timings['words'])}",
            "- Minimum confidence: "
            f"{min(word['confidence'] for word in word_timings['words'])}",
            f"- Audio SHA-256: {word_timings['audio_sha256']}",
            "- formal_export_allowed=true",
            f"- Music variants: {result['variants']}",
            f"- Rejected music: {len(rejected)}",
            "- Source integrity: passed",
        ]
        if delivery.get("reference_fit") is False:
            report.append(
                "- Gate 4 warning: delivery falls outside the selected reference; "
                "review pacing and pauses by ear"
            )
        report.extend(
            f"- {segment['segment_id']} over target: "
            f"{measured:.3f}s > {segment['target_duration']:.3f}s"
            for segment, measured in zip(script["segments"], prepared_durations)
            if measured > segment["target_duration"] + 0.05
        )
        report.extend(
            f"- {track['music_id']} [{track['license']}]: "
            f"{track['sha256']} ({track.get('source', 'library')})"
            for track in accepted
        )
        report.extend(
            f"- {music_id}: {', '.join(reasons)}"
            for music_id, reasons in rejected.items()
        )
        report.append("")
        _write_text(staging / "audio_report.md", "\n".join(report))
        _publish_group(staging, audio_dir, formal)
    return result


def _read_check_json(path: Path, label: str, errors: list):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        errors.append(f"invalid JSON: {label}")
        return None
    except (OSError, UnicodeError):
        errors.append(f"unable to read JSON: {label}")
        return None
    return value


def check_audio(job_dir: Path, probe=None, level_probe=None) -> list:
    audio_dir = job_dir / "audio"
    required = (
        "voice.wav",
        "timings.json",
        "word_timings.json",
        "captions.srt",
        "music_plan.json",
        "audio_report.md",
    )
    errors = [
        f"missing audio output: {name}"
        for name in required
        if not (audio_dir / name).is_file()
    ]
    if errors:
        return errors

    script = _read_check_json(
        job_dir / "scripts/script.json", "scripts/script.json", errors,
    )
    timings = _read_check_json(
        audio_dir / "timings.json", "audio/timings.json", errors,
    )
    music = _read_check_json(
        audio_dir / "music_plan.json", "audio/music_plan.json", errors,
    )
    settings = _read_check_json(
        job_dir / "templates/audio.json", "templates/audio.json", errors,
    )
    if script is not None and not isinstance(script, dict):
        errors.append("script must be an object")
    if timings is not None and not isinstance(timings, dict):
        errors.append("timings must be an object")
    if settings is not None and not isinstance(settings, dict):
        errors.append("audio template must be an object")
    if isinstance(script, dict) and script.get("approved") is not True:
        errors.append("script is not approved")
    if isinstance(script, dict) and not isinstance(script.get("segments"), list):
        errors.append("script segments must be a list")
    expected = (
        script.get("segments", [])
        if isinstance(script, dict) and isinstance(script.get("segments", []), list)
        else []
    )
    expected_items_are_valid = isinstance(script, dict) and isinstance(
        script.get("segments"), list,
    )
    for index, item in enumerate(expected, 1):
        if not isinstance(item, dict):
            errors.append(f"script segment must be an object: {index}")
            expected_items_are_valid = False
            continue
        if not isinstance(item.get("segment_id"), str) or not item["segment_id"]:
            errors.append(f"script segment missing segment_id: {index}")
            expected_items_are_valid = False
        if not isinstance(item.get("text"), str):
            errors.append(f"script segment text is invalid: {index}")
            expected_items_are_valid = False
    if isinstance(timings, dict) and not isinstance(timings.get("segments"), list):
        errors.append("timing segments must be a list")
    actual = (
        timings.get("segments", [])
        if isinstance(timings, dict)
        and isinstance(timings.get("segments", []), list)
        else []
    )
    policy = None
    if isinstance(script, dict) and isinstance(settings, dict):
        try:
            policy = _delivery_policy(script, settings)
        except (KeyError, TypeError, ValueError) as error:
            errors.append(str(error))
    prepared_state = _read_check_json(
        audio_dir / "prepared" / "state.json",
        "audio/prepared/state.json",
        errors,
    )
    if prepared_state is not None and not isinstance(prepared_state, dict):
        errors.append("prepared narration state mismatch")
    if (
        isinstance(script, dict)
        and isinstance(settings, dict)
        and policy is not None
        and isinstance(prepared_state, dict)
    ):
        try:
            reference_path = _voice_reference_path()
            references = _load_voice_references(reference_path)
            delivery = _delivery_record(
                script, settings, references, reference_path,
            )
            current_script_sha256 = sha256_file(
                job_dir / "scripts" / "script.json",
            )
            fingerprint = _narration_fingerprint(
                script, settings, reference_path, current_script_sha256,
            )
            state_errors = _prepared_state_errors(
                prepared_state, delivery, policy, settings,
                len(script.get("segments", [])),
            )
        except (
            KeyError, OSError, RuntimeError, StopIteration, TypeError, ValueError,
        ):
            errors.append("prepared narration state mismatch")
        else:
            if (
                prepared_state.get("fingerprint") != fingerprint
                or prepared_state.get("script_sha256") != current_script_sha256
            ):
                errors.append("prepared narration fingerprint mismatch")
            if state_errors:
                errors.append("prepared narration state mismatch")
            prepared_sha256 = prepared_state.get("prepared_sha256")
            expected_prepared = {
                "voice.wav",
                "timings.json",
                "captions.srt",
                *(
                    f"segments/{item['segment_id']}.wav"
                    for item in script["segments"]
                    if isinstance(item, dict)
                    and isinstance(item.get("segment_id"), str)
                    and item["segment_id"]
                ),
            }
            if settings.get("alignment") is not None:
                expected_prepared.add("word_timings.json")
            if (
                not isinstance(prepared_sha256, dict)
                or set(prepared_sha256) != expected_prepared
            ):
                errors.append("prepared narration state mismatch")
            else:
                for segment in expected:
                    if not isinstance(segment, dict):
                        continue
                    segment_id = segment.get("segment_id")
                    if not isinstance(segment_id, str) or not segment_id:
                        continue
                    path = audio_dir / "segments" / f"{segment_id}.wav"
                    expected_hash = prepared_sha256.get(
                        f"segments/{segment_id}.wav",
                    )
                    if path.is_file() and sha256_file(path) != expected_hash:
                        errors.append(
                            f"formal segment hash mismatch: {segment_id}",
                        )
    approved_slots_us = []
    if (
        policy is not None
        and policy["slot_policy"] == "fixed"
        and expected_items_are_valid
    ):
        try:
            approved_slots_us = _approved_segment_slots(script)
        except (KeyError, TypeError, ValueError) as error:
            errors.append(str(error))
    if script is not None and timings is not None and len(expected) != len(actual):
        errors.append("timing segment count does not match script")
    delivery_input_errors = (
        _delivery_timing_input_errors(policy, actual)
        if policy is not None and policy["slot_policy"] == "adaptive_total"
        else []
    )
    errors.extend(delivery_input_errors)
    actual_items_are_valid = True
    previous_end = 0.0
    approved_cursor_us = 0
    for index, item in enumerate(actual):
        if not isinstance(item, dict):
            actual_items_are_valid = False
            if policy is None or policy["slot_policy"] != "adaptive_total":
                errors.append(f"timing segment is not an object: {index + 1}")
            continue
        if not isinstance(item.get("segment_id"), str) or not item["segment_id"]:
            errors.append(f"timing segment_id is invalid: {index + 1}")
            actual_items_are_valid = False
        if not isinstance(item.get("text"), str):
            errors.append(f"timing text is invalid: {index + 1}")
            actual_items_are_valid = False
        if index < len(expected):
            source = expected[index]
            if isinstance(source, dict):
                if item.get("segment_id") != source.get("segment_id"):
                    errors.append(f"timing id mismatch: {item.get('segment_id')}")
                if item.get("text") != source.get("text"):
                    errors.append(f"timing text mismatch: {item.get('segment_id')}")
        start = item.get("start")
        end = item.get("end")
        seconds_are_valid = all(
            not isinstance(value, bool)
            and isinstance(value, (int, float))
            and isfinite(value)
            for value in (start, end)
        )
        if not seconds_are_valid:
            errors.append(f"invalid timing seconds: {item.get('segment_id')}")
            actual_items_are_valid = False
        elif start < previous_end:
            errors.append(f"timing overlap: {item.get('segment_id')}")
        elif end <= start:
            errors.append(f"invalid timing range: {item.get('segment_id')}")
        start_us = item.get("start_us")
        end_us = item.get("end_us")
        if (
            isinstance(start_us, int)
            and not isinstance(start_us, bool)
            and isinstance(end_us, int)
            and not isinstance(end_us, bool)
        ):
            if seconds_are_valid and round(start * 1_000_000) != start_us:
                errors.append(
                    f"timing start fields disagree: {item.get('segment_id')}"
                )
            if seconds_are_valid and round(end * 1_000_000) != end_us:
                errors.append(
                    f"timing end fields disagree: {item.get('segment_id')}"
                )
            if index < len(approved_slots_us):
                if start_us != approved_cursor_us:
                    errors.append(
                        "timing start does not match approved slot: "
                        f"{item.get('segment_id')}"
                    )
                if end_us > approved_cursor_us + approved_slots_us[index]:
                    errors.append(
                        f"timing exceeds approved slot: {item.get('segment_id')}"
                    )
        elif index < len(approved_slots_us):
            errors.append(f"timing microsecond range missing: {item.get('segment_id')}")
            actual_items_are_valid = False
        if index < len(approved_slots_us):
            approved_cursor_us += approved_slots_us[index]
        if seconds_are_valid:
            previous_end = end
    if (
        policy is not None
        and policy["slot_policy"] == "adaptive_total"
        and not delivery_input_errors
    ):
        errors.extend(_delivery_timing_errors(policy, actual))

    probe = probe or (lambda path: _duration(path, subprocess.run))
    voice_duration = probe(audio_dir / "voice.wav")
    timing_duration = None
    if isinstance(timings, dict):
        duration_us = timings.get("duration_us")
        duration = timings.get("duration")
        if isinstance(duration_us, int) and not isinstance(duration_us, bool):
            timing_duration = duration_us / 1_000_000
        elif (
            not isinstance(duration, bool)
            and isinstance(duration, (int, float))
            and isfinite(duration)
        ):
            timing_duration = duration
        else:
            errors.append("timing duration is invalid")
        if timing_duration is not None and abs(voice_duration - timing_duration) > 0.05:
            errors.append("voice duration does not match timings")
    approved_duration = (
        script.get("target_duration") if isinstance(script, dict) else None
    )
    if (
        isinstance(approved_duration, (int, float))
        and not isinstance(approved_duration, bool)
        and isfinite(approved_duration)
    ):
        strict_adaptive_duration = (
            policy is not None and policy["slot_policy"] == "adaptive_total"
        )
        if (
            round(voice_duration * 1_000_000) != round(approved_duration * 1_000_000)
            if strict_adaptive_duration
            else abs(voice_duration - approved_duration) > 0.05
        ):
            errors.append(
                "adaptive voice duration does not match approved duration"
                if strict_adaptive_duration
                else "voice duration does not match approved duration"
            )
        approved_duration_us = round(approved_duration * 1_000_000)
        if isinstance(timings, dict):
            timing_duration_us = timings.get("duration_us")
            if (
                not isinstance(timing_duration_us, int)
                or isinstance(timing_duration_us, bool)
                or timing_duration_us != approved_duration_us
            ):
                errors.append("timings duration does not match approved duration")
            duration = timings.get("duration")
            if (
                not isinstance(duration, bool)
                and isinstance(duration, (int, float))
                and isfinite(duration)
                and round(duration * 1_000_000) != timing_duration_us
            ):
                errors.append("timing duration fields disagree")

    segments_dir = audio_dir / "segments"
    if not segments_dir.is_dir():
        errors.append("missing audio output: segments")
    for index, segment in enumerate(expected):
        if (
            not isinstance(segment, dict)
            or not isinstance(segment.get("segment_id"), str)
            or not segment["segment_id"]
        ):
            continue
        segment_path = segments_dir / f"{segment['segment_id']}.wav"
        if not segment_path.is_file():
            errors.append(f"missing audio segment: {segment_path.name}")
            continue
        if index >= len(actual):
            continue
        timing = actual[index]
        if not isinstance(timing, dict):
            continue
        start_us = timing.get("start_us")
        end_us = timing.get("end_us")
        if (
            isinstance(start_us, int)
            and not isinstance(start_us, bool)
            and isinstance(end_us, int)
            and not isinstance(end_us, bool)
        ):
            timing_duration = (end_us - start_us) / 1_000_000
        else:
            continue
        if abs(probe(segment_path) - timing_duration) > 0.05:
            errors.append(
                f"segment duration does not match timing: {segment['segment_id']}"
            )

    try:
        level = (
            level_probe(audio_dir / "voice.wav")
            if level_probe is not None
            else _measure_voice_loudness(audio_dir / "voice.wav", subprocess.run)
        )
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError):
        errors.append("voice loudness analysis failed")
    else:
        if not isinstance(level, dict) or any(
            isinstance(level.get(field), bool)
            or not isinstance(level.get(field), (int, float))
            or not isfinite(level[field])
            for field in ("integrated_lufs", "true_peak_db")
        ):
            errors.append("voice loudness analysis failed")
        elif abs(level["integrated_lufs"] - _LOUDNESS_TARGET_LUFS) > 1.0:
            errors.append("voice loudness outside target")
        if (
            isinstance(level, dict)
            and isinstance(level.get("true_peak_db"), (int, float))
            and not isinstance(level.get("true_peak_db"), bool)
            and level["true_peak_db"] > _LOUDNESS_TRUE_PEAK_DB
        ):
            errors.append("voice true peak exceeds target")
    if (
        timings is not None
        and actual_items_are_valid
        and not delivery_input_errors
        and (audio_dir / "captions.srt").read_text(encoding="utf-8")
        != render_srt(actual)
    ):
        errors.append("captions do not match timings")

    try:
        word_timings = json.loads(
            (audio_dir / "word_timings.json").read_text(encoding="utf-8")
        )
    except (json.JSONDecodeError, OSError):
        errors.append("invalid formal word timings")
    else:
        if (
            isinstance(script, dict)
            and isinstance(timings, dict)
            and isinstance(settings, dict)
            and expected_items_are_valid
            and actual_items_are_valid
            and not delivery_input_errors
        ):
            alignment = settings.get("alignment")
            if alignment is None:
                errors.append("formal word timings require WhisperX alignment")
            elif not isinstance(alignment, dict):
                errors.append("alignment must be an object")
            else:
                try:
                    minimum_confidence = _minimum_word_confidence(alignment)
                except ValueError as error:
                    errors.append(str(error))
                    minimum_confidence = 0.50
                errors.extend(_formal_word_timing_errors(
                    word_timings, script, actual,
                    minimum_confidence,
                    sha256_file(audio_dir / "voice.wav"),
                    sha256_file(job_dir / "scripts/script.json"),
                    alignment.get("language"),
                ))

    if music is None:
        return errors
    try:
        variants = validate_music_variants(music)
    except ValueError as error:
        errors.append(str(error))
        return errors
    if (
        isinstance(settings, dict)
        and settings.get("music_required")
        and not variants
    ):
        errors.append("music is required but music plan is empty")
    configured_licenses = (
        settings.get("allowed_licenses", ["CC0", "CC-BY"])
        if isinstance(settings, dict) else ["CC0", "CC-BY"]
    )
    if not isinstance(configured_licenses, list) or any(
        not isinstance(license_name, str) for license_name in configured_licenses
    ):
        errors.append("allowed_licenses is invalid")
        allowed_licenses = {"CC0", "CC-BY"}
    else:
        allowed_licenses = set(configured_licenses)
    for variant in variants:
        music_id = variant["music_id"]
        source = Path(variant["file"])
        if not source.is_file():
            errors.append(f"music file missing: {music_id}")
            continue
        if variant["license"] not in allowed_licenses:
            errors.append(f"music license not allowed: {music_id}")
        if sha256_file(source) != variant["sha256"]:
            errors.append(f"music hash mismatch: {music_id}")
        if (
            variant["source_start"] < 0
            or variant["duration"] <= 0
            or variant["source_start"] + variant["duration"] > probe(source) + 0.05
        ):
            errors.append(f"music range exceeds source: {music_id}")
    return errors
