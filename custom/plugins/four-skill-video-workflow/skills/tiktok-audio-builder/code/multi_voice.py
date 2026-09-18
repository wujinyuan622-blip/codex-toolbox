"""Deterministic, fact-bound multi-voice candidate planning."""

from __future__ import annotations

import errno
import hashlib
import html
import importlib.util
import json
import random
import shutil
import subprocess
import tempfile
from datetime import date
from math import isfinite
from pathlib import Path

from tiktok_remix.audio import sha256_file, validate_multi_voice_duration
from tiktok_remix.audio import build_audio, check_audio, prepare_audio
from tiktok_remix.framework import job_file, regular_file, schema_matches
from tiktok_remix.io import atomic_write_json, atomic_write_text


REPO_ROOT = Path(__file__).parents[3]
SCHEMA_ROOT = REPO_ROOT / "schemas"
CATALOG_PATH = Path(__file__).with_name("voice_catalog.py")
VOICE_CATALOG_PATH = REPO_ROOT / "skills/tiktok-audio-builder/references/voice_catalog.json"
_ATTEMPT_ID = "attempt_001"


def _schema(name: str) -> dict:
    return json.loads((SCHEMA_ROOT / f"{name}.schema.json").read_text(encoding="utf-8"))


def _catalog_module():
    spec = importlib.util.spec_from_file_location("_multi_voice_catalog", CATALOG_PATH)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load voice catalog")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _catalog_functions():
    module = _catalog_module()
    return module.load_voice_catalog, module.eligible_voices


def _plan_sha256(plan: dict) -> str:
    payload = dict(plan)
    payload.pop("plan_sha256", None)
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _read_plan(path: Path) -> dict:
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("invalid multi-voice plan") from error
    if not isinstance(plan, dict):
        raise ValueError("invalid multi-voice plan")
    if "target_count" not in plan:
        plan["target_count"] = 5
    if not schema_matches(plan, _schema("multi-voice-plan")):
        raise ValueError("invalid multi-voice plan")
    output_fields = {
        "slots", "fallback_voice_ids", "voice_assets", "plan_sha256", "catalog_sha256",
    }
    present_outputs = output_fields & plan.keys()
    if present_outputs and present_outputs != output_fields:
        raise ValueError("incomplete planned multi-voice output")
    if present_outputs and plan["plan_sha256"] != _plan_sha256(plan):
        raise ValueError("multi-voice plan hash mismatch")
    return plan


def _batch_paths(batch_job_dir: Path) -> tuple[Path, Path, Path, Path, Path]:
    batch = Path(batch_job_dir)
    if batch.is_symlink() or not batch.is_dir():
        raise ValueError("batch job directory must be a real directory")
    for name in ("audio", "scripts"):
        directory = job_file(batch, name)
        if not directory.is_dir():
            raise ValueError(f"batch {name} directory is invalid")
    plan_path = regular_file(job_file(batch, "audio/multi_voice_plan.json"), "multi-voice plan")
    script_path = regular_file(job_file(batch, "scripts/script.json"), "raw script")
    template_path = regular_file(job_file(batch, "templates/audio.json"), "audio template")
    return batch, plan_path, script_path, template_path, job_file(batch, "audio/candidate_voices.json")


def _unique_ids(selection: dict, catalog_ids: set[str]) -> tuple[list[str], list[str], list[str]]:
    groups = tuple(selection[name] for name in (
        "locked_voice_ids", "excluded_voice_ids", "preferred_voice_ids",
    ))
    if any(len(group) != len(set(group)) for group in groups):
        raise ValueError("duplicate manual voice override")
    if not set().union(*map(set, groups)) <= catalog_ids:
        raise ValueError("unknown voice override")
    if any(set(left) & set(right) for index, left in enumerate(groups) for right in groups[index + 1:]):
        raise ValueError("conflicting manual voice override")
    return groups


def _validate_plan_constraints(plan: dict, script: dict) -> None:
    validate_multi_voice_duration(plan["target_duration_us"])
    if script.get("approved") is not True:
        raise ValueError("script is not approved")
    legacy_duration = script.get("target_duration")
    approved_us = script.get("target_duration_us")
    if approved_us is not None:
        approved_us = validate_multi_voice_duration(approved_us)
    if legacy_duration is not None:
        if (
            isinstance(legacy_duration, bool)
            or not isinstance(legacy_duration, (int, float))
            or not isfinite(legacy_duration)
        ):
            raise ValueError("approved script duration is invalid")
        legacy_us = validate_multi_voice_duration(round(legacy_duration * 1_000_000))
        if approved_us is not None and approved_us != legacy_us:
            raise ValueError("approved script duration fields do not match")
        approved_us = legacy_us
    if approved_us is None:
        raise ValueError("approved script duration is required")
    if approved_us != plan["target_duration_us"]:
        raise ValueError("multi-voice duration does not match approved script duration")
    if len(plan["slot_profiles"]) != plan["target_count"]:
        raise ValueError("slot profile count does not match target count")
    if plan["delivery"]["speed_min"] > plan["delivery"]["speed_max"]:
        raise ValueError("invalid multi-voice speed range")


def _candidate_ledger(plan: dict, eligible: list[dict], excluded: list[str]) -> dict:
    return {
        "version": "1.0",
        "language": plan["language"],
        "candidates": [
            {"voice_id": voice_id, "status": "excluded", "exclusion_reason": "manual exclusion"}
            for voice_id in excluded
        ] + [
            {"voice_id": voice["voice_id"], "status": "eligible"}
            for voice in eligible
        ],
    }


def _real_directory(path: Path, label: str) -> Path:
    if path.is_symlink() or not path.is_dir():
        raise ValueError(f"{label} must be a real directory")
    return path


def _audio_template(
    template_path: Path, catalog_ids: set[str] | None = None,
) -> tuple[dict, dict]:
    try:
        settings = json.loads(template_path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("invalid audio template") from error
    if not isinstance(settings, dict) or not isinstance(settings.get("tts"), dict):
        raise ValueError("audio template tts must be an object")
    if not isinstance(settings.get("delivery"), dict):
        raise ValueError("audio template delivery must be an object")
    overrides = settings.pop("voice_speed_overrides", {})
    if not isinstance(overrides, dict):
        raise ValueError("voice_speed_overrides must be an object")
    if overrides:
        speed_min, speed_max = settings.get("speed_min"), settings.get("speed_max")
        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not isfinite(value)
            for value in (speed_min, speed_max)
        ) or speed_min > speed_max:
            raise ValueError("audio template speed range is invalid")
        for voice_id, speed in overrides.items():
            if catalog_ids is not None and voice_id not in catalog_ids:
                raise ValueError("unknown voice speed override")
            if (
                isinstance(speed, bool)
                or not isinstance(speed, (int, float))
                or not isfinite(speed)
            ):
                raise ValueError("voice speed override must be numeric")
            if not speed_min <= speed <= speed_max:
                raise ValueError("voice speed override is outside configured bounds")
    return settings, overrides


def _child_template(template_path: Path, slot: dict) -> bytes:
    settings, overrides = _audio_template(template_path)
    settings["tts"]["voice"] = slot["voice_id"]
    if slot["voice_id"] in overrides:
        settings["tts"]["speed"] = overrides[slot["voice_id"]]
    settings["tts"]["voice_asset"] = {
        "voice_id": slot["voice_id"], "sha256": slot["asset_sha256"],
    }
    settings["delivery"]["pause_profile"] = slot["profile"]
    return (json.dumps(settings, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _child_inputs(
    script_path: Path, template_path: Path, slot: dict, attempt_id: str = _ATTEMPT_ID,
) -> tuple[str, dict[str, bytes]]:
    relative = f"audio/voices/{slot['slot_id']}/{attempt_id}"
    template = _child_template(template_path, slot)
    manifest = {
        "script_sha256": sha256_file(script_path),
        "template_sha256": sha256_file(template_path),
        "voice_id": slot["voice_id"],
        "voice_asset_sha256": slot["asset_sha256"],
        "profile": slot["profile"],
    }
    inputs = {
        "scripts/script.json": script_path.read_bytes(),
        "templates/audio.json": template,
    }
    inputs["audio/input_manifest.json"] = (
        json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    return relative, inputs


def _verify_child_inputs(child: Path, expected: dict[str, bytes]) -> None:
    _real_directory(child, "child job directory")
    for name in ("scripts", "templates", "audio"):
        _real_directory(job_file(child, name), f"child {name} directory")
    for relative, content in expected.items():
        path = regular_file(job_file(child, relative), f"child input {relative}")
        if path.read_bytes() != content:
            raise ValueError("existing child input differs")


def _create_child_inputs(
    batch: Path, script_path: Path, template_path: Path, slots: list[dict],
    attempt_id: str = _ATTEMPT_ID,
) -> list[dict]:
    children = job_file(batch, "audio/voices")
    children.mkdir(exist_ok=True)
    _real_directory(children, "voice child root")
    output = []
    for slot in slots:
        relative, expected = _child_inputs(script_path, template_path, slot, attempt_id)
        child = job_file(batch, relative)
        if child.exists():
            _verify_child_inputs(child, expected)
        else:
            slot_root = job_file(batch, f"audio/voices/{slot['slot_id']}")
            slot_root.mkdir(exist_ok=True)
            _real_directory(slot_root, "voice slot directory")
            staging = Path(tempfile.mkdtemp(prefix=f".{attempt_id}-", dir=slot_root))
            try:
                for path, content in expected.items():
                    destination = job_file(staging, path)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(content)
                _verify_child_inputs(staging, expected)
                staging.replace(child)
                _verify_child_inputs(child, expected)
            except Exception:
                if staging.exists():
                    shutil.rmtree(staging)
                raise
        output.append(dict(slot, child_job=relative))
    return output


def plan_multi_voice(batch_job_dir: Path) -> dict:
    """Validate and persist deterministic slots without generating audio."""
    batch, plan_path, script_path, template_path, candidate_path = _batch_paths(batch_job_dir)
    plan = _read_plan(plan_path)
    try:
        script = json.loads(script_path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("invalid approved script") from error
    if not isinstance(script, dict):
        raise ValueError("invalid approved script")
    _validate_plan_constraints(plan, script)
    if plan["script_sha256"] != sha256_file(script_path):
        raise ValueError("multi-voice plan script hash mismatch")

    load_voice_catalog, eligible_voices = _catalog_functions()
    catalog_path = regular_file(VOICE_CATALOG_PATH, "voice catalog")
    catalog_sha256 = sha256_file(catalog_path)
    if "catalog_sha256" in plan and plan["catalog_sha256"] != catalog_sha256:
        raise ValueError("multi-voice plan catalog hash mismatch")
    catalog = load_voice_catalog(catalog_path)
    catalog_ids = {voice["voice_id"] for voice in catalog["voices"]}
    _audio_template(template_path, catalog_ids)
    locked, excluded, preferred = _unique_ids(plan["selection"], catalog_ids)
    eligible = eligible_voices(catalog, language=plan["language"], excluded=set(excluded))
    eligible_by_id = {voice["voice_id"]: voice for voice in eligible}
    if any(voice_id not in eligible_by_id for voice_id in locked + preferred):
        raise ValueError("manual voice override fails catalog hard filters")

    remaining = [voice["voice_id"] for voice in eligible if voice["voice_id"] not in set(locked + preferred)]
    randomizer = random.Random(plan["selection"]["seed"])
    # All remaining voices are equal after hard filters; seed only breaks that tie.
    seeded_tiebreak = {voice_id: randomizer.random() for voice_id in remaining}
    remaining.sort(key=lambda voice_id: (0, seeded_tiebreak[voice_id], voice_id))
    ordered_ids = locked + preferred + remaining
    if len(ordered_ids) < plan["target_count"]:
        raise ValueError("insufficient eligible voices")
    if len(locked) + len(preferred) > plan["target_count"]:
        raise ValueError("manual voice overrides exceed target count")

    result = dict(plan)
    voice_assets = {voice_id: eligible_by_id[voice_id]["asset_sha256"] for voice_id in ordered_ids}
    result["slots"] = [
        {"slot_id": f"slot_{index:03d}", "voice_id": voice_id,
         "asset_sha256": voice_assets[voice_id], "profile": profile}
        for index, (voice_id, profile) in enumerate(
            zip(ordered_ids[:plan["target_count"]], plan["slot_profiles"]), 1
        )
    ]
    result["fallback_voice_ids"] = ordered_ids[plan["target_count"]:]
    result["voice_assets"] = voice_assets
    result["catalog_sha256"] = catalog_sha256
    result["plan_sha256"] = _plan_sha256(result)
    candidates = _candidate_ledger(plan, eligible, excluded)
    if not schema_matches(result, _schema("multi-voice-plan")):
        raise ValueError("invalid planned multi-voice output")
    if not schema_matches(candidates, _schema("candidate-voices")):
        raise ValueError("invalid candidate voice output")
    if result["plan_sha256"] != _plan_sha256(result):
        raise ValueError("multi-voice plan hash mismatch")
    child_slots = _create_child_inputs(batch, script_path, template_path, result["slots"])
    atomic_write_json(plan_path, result)
    atomic_write_json(candidate_path, candidates)
    return dict(result, slots=child_slots)


_ENVIRONMENT_MARKERS = (
    "metal", "mps", "cuda", "device unavailable", "out of memory",
    "executable unavailable", "model unavailable", "command not found",
    "no such file or directory", "permission denied", "operation not permitted",
    "read-only file system", "no space left on device",
)
_BLOCKED_FAILURE_MARKERS = (
    "hash mismatch", "fingerprint", "script input", "script hash", "script mismatch",
    "script is not approved", "template input", "template hash", "template mismatch",
    "audio template",
    "input manifest", "stale", "changed", "invalid json", "corrupt formal",
    "fixed music", "music source changed", "prepared narration state incomplete",
)
_TECHNICAL_FAILURE_MARKERS = (
    "tts produced no wav", "whisperx alignment failed", "invalid whisperx output",
    "whisperx word", "alignment output", "alignment command",
    "narration generation did not complete", "prepared voice duration",
    "prepared timings", "speed correction", "speed bounds", "does not fit",
    "exceeds approved", "loudness", "true peak", "invalid loudnorm",
    "audio output invalid", "candidate technical failure",
)
_TECHNICAL_COMMAND_MARKERS = (
    "ffmpeg", "ffprobe", "mlx_audio", "whisperx", "loudnorm", "tts", "alignment",
)
_ENVIRONMENT_ERRNOS = {errno.EACCES, errno.ENOSPC, errno.EROFS}
_BLOCKED_CHECK_MARKERS = (
    "hash mismatch", "changed", "stale", "fingerprint", "script input",
    "script is not approved", "script must be", "script segment", "template",
    "invalid json", "unable to read json", "input manifest", "corrupt",
    "missing formal", "fixed music", "prepared narration state mismatch",
)
_ENVIRONMENT_CHECK_MARKERS = _ENVIRONMENT_MARKERS
_TECHNICAL_CHECK_MARKERS = (
    "candidate technical failure", "whisperx", "word", "timing", "duration",
    "loudness", "true peak", "missing audio output",
)


def _failure_text(error: Exception) -> str:
    parts = [str(error)]
    if isinstance(error, subprocess.CalledProcessError):
        parts.extend((str(error.cmd), str(error.stdout or ""), str(error.stderr or "")))
    if isinstance(error, FileNotFoundError):
        parts.append(str(error.filename or ""))
    return " ".join(parts).lower()


def _failure_kind(error: Exception) -> str:
    message = _failure_text(error)
    if any(marker in message for marker in _BLOCKED_FAILURE_MARKERS):
        return "blocked"
    if isinstance(error, PermissionError) or (
        isinstance(error, OSError) and error.errno in _ENVIRONMENT_ERRNOS
    ):
        return "environment"
    if any(marker in message for marker in _ENVIRONMENT_MARKERS):
        return "environment"
    if isinstance(error, FileNotFoundError) and any(
        marker in message for marker in _TECHNICAL_COMMAND_MARKERS
    ):
        return "environment"
    if any(marker in message for marker in _TECHNICAL_FAILURE_MARKERS):
        return "technical"
    if isinstance(error, subprocess.CalledProcessError) and any(
        marker in message for marker in _TECHNICAL_COMMAND_MARKERS
    ):
        return "technical"
    return "blocked"


def _check_failure_kind(errors: list) -> str:
    message = "\n".join(map(str, errors)).lower()
    if any(marker in message for marker in _BLOCKED_CHECK_MARKERS):
        return "blocked"
    if any(marker in message for marker in _ENVIRONMENT_CHECK_MARKERS):
        return "environment"
    if any(marker in message for marker in _TECHNICAL_CHECK_MARKERS):
        return "technical"
    return "blocked"


def _state_path(batch: Path) -> Path:
    return job_file(batch, "audio/batch_state.json")


def _write_state(path: Path, state: dict) -> None:
    try:
        atomic_write_json(path, state)
    except OSError as error:
        raise OSError(
            error.errno, f"batch state persistence failed: {error}",
        ) from error


def _batch_state(plan: dict) -> dict:
    slots = [
        {
            "slot_id": slot["slot_id"],
            "candidate_index": index,
            "voice_id": slot["voice_id"],
            "attempt_id": _ATTEMPT_ID,
            "child_job": f"audio/voices/{slot['slot_id']}/{_ATTEMPT_ID}",
            "music_bound": False,
            "status": "pending",
        }
        for index, slot in enumerate(plan["slots"])
    ]
    return {
        "version": "1.0",
        "batch_id": plan["plan_sha256"],
        "status": "pending",
        "queue_cursor": 0,
        "slots": slots,
        "voices": [
            {"voice_id": voice_id, "status": "pending"}
            for voice_id in [
                *(slot["voice_id"] for slot in plan["slots"]),
                *plan["fallback_voice_ids"],
            ]
        ],
    }


def _children_are_input_only(
    batch: Path, plan: dict, script_path: Path, template_path: Path,
) -> bool:
    root = job_file(batch, "audio/voices")
    allowed = set()
    for slot in plan["slots"]:
        relative, expected = _child_inputs(script_path, template_path, slot)
        child = job_file(batch, relative)
        _verify_child_inputs(child, expected)
        child_relative = Path(relative).relative_to("audio/voices")
        for parent in child_relative.parents:
            if str(parent) != ".":
                allowed.add(str(parent))
        allowed.add(str(child_relative))
        for name in expected:
            path = child_relative / name
            allowed.add(str(path))
            for parent in path.parents:
                if str(parent) != ".":
                    allowed.add(str(parent))
    actual = {
        str(path.relative_to(root)) for path in root.rglob("*")
    }
    return actual == allowed and not any(path.is_symlink() for path in root.rglob("*"))


def _read_state(
    path: Path, plan: dict, batch: Path, script_path: Path, template_path: Path,
) -> dict:
    if path.is_symlink():
        raise ValueError("batch state must be a regular file")
    if not path.exists():
        if not _children_are_input_only(batch, plan, script_path, template_path):
            raise ValueError("batch state is missing after child progress")
        return _batch_state(plan)
    try:
        state = json.loads(regular_file(path, "batch state").read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("invalid batch state") from error
    expected = [
        *(slot["voice_id"] for slot in plan["slots"]),
        *plan["fallback_voice_ids"],
    ]
    if (
        not schema_matches(state, _schema("batch-state"))
        or state["batch_id"] != plan["plan_sha256"]
        or [item["voice_id"] for item in state["voices"]] != expected
        or not _state_matches_plan(state, plan)
    ):
        raise ValueError("batch input identity changed")
    return state


def _state_matches_plan(state: dict, plan: dict) -> bool:
    target = len(plan["slots"])
    cursor = state["queue_cursor"]
    if (
        cursor > len(plan["fallback_voice_ids"])
        or len(state["slots"]) != target
        or (state["status"] == "completed" and any(
            slot["status"] != "completed" for slot in state["slots"]
        ))
    ):
        return False
    candidates = [
        *(slot["voice_id"] for slot in plan["slots"]),
        *plan["fallback_voice_ids"],
    ]
    used = set()
    for index, (planned, slot) in enumerate(zip(plan["slots"], state["slots"])):
        candidate_index = slot["candidate_index"]
        if (
            slot["slot_id"] != planned["slot_id"]
            or candidate_index >= len(candidates)
            or candidate_index in used
            or slot["voice_id"] != candidates[candidate_index]
            or slot["child_job"] != f"audio/voices/{slot['slot_id']}/{slot['attempt_id']}"
            or (candidate_index == index and slot["attempt_id"] != _ATTEMPT_ID)
            or (candidate_index != index and slot["attempt_id"] == _ATTEMPT_ID)
            or (candidate_index != index and not target <= candidate_index < target + cursor)
            or (
                slot["status"] in {"running", "failed", "completed"}
                and not slot["music_bound"]
            )
        ):
            return False
        used.add(candidate_index)
        expected_status = slot["status"] if slot["status"] != "blocked" else None
        if expected_status is not None and state["voices"][candidate_index]["status"] != expected_status:
            return False
    for index in range(target + cursor):
        if index not in used and state["voices"][index]["status"] not in {"failed", "human_rejected"}:
            return False
    return True


def _slot_candidate(plan: dict, slot: dict) -> dict:
    planned = next(item for item in plan["slots"] if item["slot_id"] == slot["slot_id"])
    return dict(
        planned,
        voice_id=slot["voice_id"],
        asset_sha256=plan["voice_assets"][slot["voice_id"]],
    )


def _verify_batch_identity(
    batch: Path, plan: dict, script_path: Path, template_path: Path, state: dict,
    music_selection: dict, catalog_path: Path = None,
) -> None:
    if plan["script_sha256"] != sha256_file(script_path):
        raise ValueError("batch input identity changed")
    catalog_path = regular_file(
        VOICE_CATALOG_PATH if catalog_path is None else catalog_path,
        "voice catalog",
    )
    if plan["catalog_sha256"] != sha256_file(catalog_path):
        raise ValueError("batch input identity changed")
    load_voice_catalog, eligible_voices = _catalog_functions()
    catalog = load_voice_catalog(catalog_path)
    eligible = {
        voice["voice_id"]: voice for voice in eligible_voices(
            catalog,
            language=plan["language"],
            excluded=set(plan["selection"]["excluded_voice_ids"]),
        )
    }
    planned_ids = [
        *(slot["voice_id"] for slot in plan["slots"]),
        *plan["fallback_voice_ids"],
    ]
    if any(
        voice_id not in eligible
        or plan["voice_assets"].get(voice_id) != eligible[voice_id]["asset_sha256"]
        for voice_id in planned_ids
    ):
        raise ValueError("planned voice eligibility changed")
    adopted = _adoption_sources(batch)
    for slot in state["slots"]:
        adopted_child = (
            adopted is not None and _verify_adopted_child(batch, slot, adopted)
        )
        candidate = _slot_candidate(plan, slot)
        _, expected = _child_inputs(
            script_path, template_path, candidate, slot["attempt_id"],
        )
        child = job_file(batch, slot["child_job"])
        if not adopted_child:
            _verify_child_inputs(child, expected)
        else:
            _real_directory(child, "child job directory")
            _real_directory(job_file(child, "scripts"), "child scripts directory")
            _real_directory(job_file(child, "templates"), "child templates directory")
            _real_directory(job_file(child, "audio"), "child audio directory")
            if regular_file(job_file(child, "scripts/script.json"), "child script").read_bytes() != script_path.read_bytes():
                raise ValueError("existing child input differs")
            settings = _read_json_object(job_file(child, "templates/audio.json"), "child audio template")
            if settings.get("tts", {}).get("voice") != slot["voice_id"] and Path(settings.get("tts", {}).get("voice", "")).stem != slot["voice_id"]:
                raise ValueError("existing child input differs")
            if settings.get("delivery", {}).get("pause_profile") != candidate["profile"]:
                raise ValueError("existing child input differs")
        selection_path = child / "audio/music_selection.json"
        if selection_path.is_symlink():
            raise ValueError("fixed music selection must be a regular file")
        if selection_path.exists() and not adopted_child:
            _verify_music_selection(child, music_selection)
        elif not selection_path.exists() and slot["music_bound"]:
            raise ValueError("fixed music selection is missing after binding")


def _safe_source(batch: Path, relative: str) -> Path:
    path = Path(relative)
    if path.is_absolute() or len(path.parts) != 1 or path.parts[0] in {".", ".."}:
        raise ValueError("adoption source must be a sibling job name")
    source = batch.parent / path
    if source.is_symlink() or not source.is_dir():
        raise ValueError("adoption source must be a real sibling directory")
    if source.stat().st_dev != batch.parent.stat().st_dev:
        raise ValueError("adoption source must be on the same filesystem")
    if any(item.is_symlink() for item in source.rglob("*")):
        raise ValueError("adoption source must not contain symlinks")
    return source


def _adoption_sources(batch: Path) -> dict | None:
    path = job_file(batch, "audio/adoption_sources.json")
    if not path.exists() and not path.is_symlink():
        return None
    document = _read_json_object(path, "audio/adoption_sources.json")
    if document.get("version") != "1.0" or not isinstance(document.get("sources"), list):
        raise ValueError("invalid adoption sources")
    return document


def _verify_adopted_child(batch: Path, slot: dict, adoption: dict) -> bool:
    matches = [item for item in adoption["sources"] if item.get("child_job") == slot["child_job"]]
    if not matches:
        return False
    if len(matches) != 1 or matches[0].get("voice_id") != slot["voice_id"]:
        raise ValueError("adoption source identity mismatch")
    record = matches[0]
    source = _safe_source(batch, record.get("source_job", ""))
    child = job_file(batch, slot["child_job"])
    files = record.get("files")
    required = {
        "scripts/script.json", "templates/audio.json",
        "audio/voice.wav", "audio/timings.json", "audio/word_timings.json",
        "audio/music_selection.json", "audio/music_plan.json",
        "audio/prepared/state.json",
    }
    if not isinstance(files, dict) or not required <= set(files):
        raise ValueError("adoption source file set mismatch")
    for relative, digest in files.items():
        source_file = regular_file(job_file(source, relative), "adoption source file")
        child_file = regular_file(job_file(child, relative), "adopted child file")
        if (
            source_file.stat().st_ino != child_file.stat().st_ino
            or source_file.stat().st_dev != child_file.stat().st_dev
            or sha256_file(source_file) != digest
            or sha256_file(child_file) != digest
        ):
            raise ValueError("adoption source file identity mismatch")
    return True


def _verify_music_library(music_library: Path | None, plan: dict) -> dict:
    if music_library is None:
        raise ValueError("music library is required")
    library = _real_directory(Path(music_library), "music library")
    manifest_path = regular_file(library / "music.json", "music manifest")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("invalid music manifest") from error
    tracks = manifest.get("tracks") if isinstance(manifest, dict) else None
    if not isinstance(tracks, list) or any(not isinstance(track, dict) for track in tracks):
        raise ValueError("invalid music manifest")
    matches = [track for track in tracks if track.get("music_id") == plan["music"]["track_id"]]
    if len(matches) != 1:
        raise ValueError("planned music track must exist exactly once")
    track_path = regular_file(
        job_file(library, matches[0].get("file")), "planned music track",
    )
    if sha256_file(track_path) != plan["music"]["sha256"]:
        raise ValueError("planned music hash mismatch")
    return {
        "track_id": plan["music"]["track_id"],
        "sha256": plan["music"]["sha256"],
        "path": str(track_path.resolve()),
    }


def _music_selection(track_id: str) -> dict:
    return {
        "brief": {},
        "rankings": [{
            "music_id": track_id,
            "reason": "fixed batch control",
            "score": 100,
        }],
    }


def _verify_music_selection(child: Path, expected: dict) -> None:
    path = child / "audio/music_selection.json"
    actual = _read_json_object(path, "audio/music_selection.json")
    expected_bytes = (json.dumps(expected, indent=2) + "\n").encode("utf-8")
    if actual != expected or regular_file(path, "fixed music selection").read_bytes() != expected_bytes:
        raise ValueError("fixed music selection mismatch")


def _bind_music_selection(
    child: Path, script_path: Path, template_path: Path, candidate: dict,
    state: dict, state_path: Path, slot: dict, selection: dict,
) -> None:
    _, expected = _child_inputs(
        script_path, template_path, candidate, slot["attempt_id"],
    )
    _verify_child_inputs(child, expected)
    selection_path = child / "audio/music_selection.json"
    if selection_path.is_symlink():
        raise ValueError("fixed music selection must be a regular file")
    if selection_path.exists():
        _verify_music_selection(child, selection)
    else:
        if slot["music_bound"]:
            raise ValueError("fixed music selection is missing after binding")
        atomic_write_json(selection_path, selection)
        _verify_music_selection(child, selection)
    if not slot["music_bound"]:
        slot["music_bound"] = True
        try:
            _write_state(state_path, state)
        except Exception:
            slot["music_bound"] = False
            raise


def _next_attempt_id(batch: Path, slot_id: str) -> str:
    root = job_file(batch, f"audio/voices/{slot_id}")
    _real_directory(root, "voice slot directory")
    numbers = []
    for path in root.iterdir():
        if path.is_symlink() or not path.is_dir():
            raise ValueError("voice attempt directory is invalid")
        if not path.name.startswith("attempt_") or len(path.name) != 11 or not path.name[8:].isdigit():
            raise ValueError("invalid voice attempt name")
        numbers.append(int(path.name[8:]))
    return f"attempt_{max(numbers, default=0) + 1:03d}"


def _fallback_child(
    batch: Path, script_path: Path, template_path: Path, plan: dict, slot: dict,
    voice_id: str, attempt_id: str,
) -> Path:
    fallback = dict(
        slot, voice_id=voice_id, asset_sha256=plan["voice_assets"][voice_id],
    )
    return job_file(batch, _create_child_inputs(
        batch, script_path, template_path, [fallback], attempt_id,
    )[0]["child_job"])


def _result(
    plan: dict | None, state: dict | None, *, status: str, reason: str | None = None,
) -> dict:
    records = state["voices"] if state is not None else []
    failed = [
        dict(
            voice_id=item["voice_id"],
            error=item.get("reason", "technical failure"),
            **({"failure": item["failure"]} if "failure" in item else {}),
        )
        for item in records if item["status"] == "failed"
    ]
    suggested_actions = sorted({
        item["failure"]["suggested_action"]
        for item in records
        if isinstance(item.get("failure"), dict)
        and isinstance(item["failure"].get("suggested_action"), str)
    })
    cursor = 0 if state is None else state["queue_cursor"]
    fallbacks = [] if plan is None else list(plan["fallback_voice_ids"][cursor:])
    successful = []
    if plan is not None and state is not None:
        planned = {slot["slot_id"]: slot for slot in plan["slots"]}
        successful = [
            dict(
                planned[slot["slot_id"]], voice_id=slot["voice_id"],
                asset_sha256=plan["voice_assets"][slot["voice_id"]],
                child_job=slot["child_job"],
            )
            for slot in state["slots"] if slot["status"] == "completed"
        ]
    result = {
        "status": status,
        "queue_cursor": cursor,
        "fallback_voice_ids": fallbacks,
        "failed_attempts": failed,
        "successful_slots": successful,
    }
    if reason is not None:
        result["reason"] = reason
    if suggested_actions:
        result["suggested_actions"] = suggested_actions
    return result


def _set_voice(
    state: dict, index: int, status: str, reason: str | None = None,
    failure: dict | None = None,
) -> None:
    record = state["voices"][index]
    record["status"] = status
    if reason is None:
        record.pop("reason", None)
    else:
        record["reason"] = reason
    if failure is None:
        record.pop("failure", None)
    else:
        record["failure"] = failure


def _set_slot(slot: dict, status: str, reason: str | None = None) -> None:
    slot["status"] = status
    if reason is None:
        slot.pop("reason", None)
    else:
        slot["reason"] = reason


def _block(
    path: Path, plan: dict, state: dict, slot: dict | None, reason: str,
    *, environment: bool = False,
) -> dict:
    state["status"] = "blocked"
    if slot is not None:
        if environment and slot["status"] == "completed":
            slot["reason"] = reason
        else:
            _set_slot(slot, "pending" if environment else "blocked", reason)
        if environment and slot["status"] != "completed":
            _set_voice(state, slot["candidate_index"], "pending", reason)
    try:
        _write_state(path, state)
    except OSError as error:
        return _result(
            plan, state, status="environment_blocked",
            reason=f"{reason}; {error}",
        )
    return _result(
        plan, state, status="environment_blocked" if environment else "blocked",
        reason=reason,
    )


def _block_failure(
    path: Path, plan: dict, state: dict, slot: dict | None, error: Exception,
    *, preserve_failed: bool = False,
) -> dict:
    reason = str(error)
    environment = _failure_kind(error) == "environment"
    if environment and preserve_failed and slot is not None:
        state["status"] = "blocked"
        slot["reason"] = reason
        try:
            _write_state(path, state)
        except OSError as state_error:
            return _result(
                plan, state, status="environment_blocked",
                reason=f"{reason}; {state_error}",
            )
        return _result(
            plan, state, status="environment_blocked", reason=reason,
        )
    return _block(
        path, plan, state, slot, reason, environment=environment,
    )


def _read_json_object(path: Path, label: str) -> dict:
    try:
        value = json.loads(regular_file(path, label).read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid JSON: {label}") from error
    if not isinstance(value, dict):
        raise ValueError(f"invalid JSON: {label}")
    return value


def _verify_prepared_music(child: Path, music: dict) -> None:
    _verify_music_selection(child, _music_selection(music["track_id"]))
    candidates = _read_json_object(
        child / "audio/music_candidates.json", "audio/music_candidates.json",
    )
    tracks = candidates.get("tracks")
    matches = (
        [track for track in tracks if isinstance(track, dict) and track.get("music_id") == music["track_id"]]
        if isinstance(tracks, list) else []
    )
    if len(matches) != 1:
        raise ValueError("fixed music candidate mismatch")
    track = matches[0]
    source = regular_file(Path(track.get("file", "")), "fixed music candidate")
    if (
        str(source.resolve()) != music["path"]
        or track.get("sha256") != music["sha256"]
        or sha256_file(source) != music["sha256"]
    ):
        raise ValueError("fixed music candidate hash mismatch")


def _verify_built_music(child: Path, music: dict) -> None:
    document = _read_json_object(
        child / "audio/music_plan.json", "audio/music_plan.json",
    )
    variants = document.get("variants")
    if (
        not isinstance(variants, list)
        or not variants
        or any(
            not isinstance(variant, dict)
            or variant.get("music_id") != music["track_id"]
            or variant.get("sha256") != music["sha256"]
            for variant in variants
        )
    ):
        raise ValueError("fixed music plan mismatch")


def _verify_fixed_music_outputs(child: Path, music: dict) -> None:
    _verify_prepared_music(child, music)
    _verify_built_music(child, music)


def _single_voice_run(child: Path, music_library: Path | None, music: dict) -> list:
    prepare_audio(child, music_library=music_library)
    _verify_prepared_music(child, music)
    build_audio(child)
    _verify_built_music(child, music)
    return check_audio(child)


def _run_candidate(
    run, child: Path, music_library, music: dict,
    state: dict, state_path: Path, slot: dict,
):
    index = slot["candidate_index"]
    _set_slot(slot, "running")
    _set_voice(state, index, "running")
    _write_state(state_path, state)
    try:
        errors = run(child, music_library, music)
    except Exception as error:
        return _failure_kind(error), str(error), getattr(error, "failure", None)
    errors = [] if errors is None else errors
    return (
        (_check_failure_kind(errors), "; ".join(map(str, errors)), None)
        if errors else ("success", "", None)
    )


def _run_batch(
    batch: Path, plan: dict, script_path: Path, template_path: Path,
    state_path: Path, state: dict, music_library: Path | None, music: dict,
    music_selection: dict,
) -> dict:
    state["status"] = "running"
    _write_state(state_path, state)

    for slot_index, planned_slot in enumerate(plan["slots"]):
        slot = state["slots"][slot_index]
        while True:
            candidate_index = slot["candidate_index"]
            child = job_file(batch, slot["child_job"])
            if slot["status"] == "blocked":
                return _block(
                    state_path, plan, state, slot,
                    slot.get("reason", "slot is blocked"),
                )
            if slot["status"] != "failed":
                try:
                    _bind_music_selection(
                        child, script_path, template_path,
                        _slot_candidate(plan, slot), state, state_path, slot,
                        music_selection,
                    )
                except OSError:
                    raise
                except Exception as error:
                    return _block_failure(state_path, plan, state, slot, error)

            can_recover = slot["status"] == "completed" or all(
                (child / relative).is_file()
                for relative in ("audio/music_candidates.json", "audio/music_plan.json")
            )
            if slot["status"] in {"completed", "running"} and can_recover:
                try:
                    _verify_fixed_music_outputs(child, music)
                    errors = check_audio(child)
                    _verify_fixed_music_outputs(child, music)
                except Exception as error:
                    return _block_failure(state_path, plan, state, slot, error)
                else:
                    if not errors:
                        if slot["status"] == "running":
                            _set_voice(state, candidate_index, "completed")
                            _set_slot(slot, "completed")
                            _write_state(state_path, state)
                        break
                    if (
                        slot["status"] == "completed"
                        or _check_failure_kind(errors) != "technical"
                    ):
                        reason = "; ".join(map(str, errors))
                        return _block(
                            state_path, plan, state, slot, reason,
                            environment=_check_failure_kind(errors) == "environment",
                        )

            if slot["status"] != "failed":
                kind, reason, failure = _run_candidate(
                    _single_voice_run, child, music_library, music,
                    state, state_path, slot,
                )
                if kind == "success":
                    _set_voice(state, candidate_index, "completed")
                    _set_slot(slot, "completed")
                    _write_state(state_path, state)
                    break
                if kind == "environment":
                    return _block(state_path, plan, state, slot, reason, environment=True)
                if kind == "blocked":
                    return _block(state_path, plan, state, slot, reason)

                _set_voice(
                    state, candidate_index, "failed", reason,
                    failure=failure if kind == "technical" else None,
                )
                _set_slot(slot, "failed", reason)
                _write_state(state_path, state)
            cursor = state["queue_cursor"]
            if cursor >= len(plan["fallback_voice_ids"]):
                return _block(
                    state_path, plan, state, slot, "insufficient fallback voices",
                )
            fallback_index = len(plan["slots"]) + cursor
            fallback_id = plan["fallback_voice_ids"][cursor]
            try:
                attempt_id = _next_attempt_id(batch, planned_slot["slot_id"])
                fallback_child = _fallback_child(
                    batch, script_path, template_path, plan, planned_slot,
                    fallback_id, attempt_id,
                )
            except Exception as error:
                return _block_failure(
                    state_path, plan, state, slot, error, preserve_failed=True,
                )
            state["queue_cursor"] = cursor + 1
            slot.update({
                "candidate_index": fallback_index,
                "voice_id": fallback_id,
                "attempt_id": attempt_id,
                "child_job": str(fallback_child.relative_to(batch.resolve())),
                "music_bound": False,
            })
            _set_slot(slot, "pending")
            _set_voice(state, fallback_index, "pending")
            _write_state(state_path, state)

    state["status"] = "completed"
    _write_state(state_path, state)
    return _result(plan, state, status="completed")


def _apply_gate4_replacements(
    batch: Path, plan: dict, script_path: Path, template_path: Path,
    state_path: Path, state: dict,
) -> tuple[dict, bool]:
    decision_path = job_file(batch, "reviews/gate_04/decision.json")
    if not decision_path.exists() and not decision_path.is_symlink():
        return state, False
    decision = _read_json_object(decision_path, "Gate 4 decision")
    if decision.get("decision") == "approved":
        return state, False
    if not schema_matches(decision, _schema("multi-voice-gate4-decision")):
        raise ValueError("invalid Gate 4 decision")
    matrix_path = regular_file(
        job_file(batch, "audio/technical_matrix.json"), "technical matrix",
    )
    matrix = _read_json_object(matrix_path, "technical matrix")
    if (
        decision["decision"] not in {"rejected", "changes_requested"}
        or state["status"] != "completed"
        or decision["plan_sha256"] != plan["plan_sha256"]
        or decision["target_count"] != plan["target_count"]
        or decision["technical_matrix_sha256"] != sha256_file(matrix_path)
        or matrix.get("plan_sha256") != plan["plan_sha256"]
        or matrix.get("target_count") != plan["target_count"]
        or not schema_matches(matrix, _schema("technical-matrix"))
    ):
        raise ValueError("Gate 4 replacement decision is stale")
    current = {
        (row["slot_id"], row["voice_id"], row["formal_sha256"]["voice"]): row
        for row in matrix.get("rows", [])
    }
    rejected = [
        current.get((item["slot_id"], item["voice_id"], item["voice_sha256"]))
        for item in decision["voices"]
    ]
    state_identity = {
        (slot["slot_id"], slot["voice_id"])
        for slot in state["slots"] if slot["status"] == "completed"
    }
    if (
        any(item is None for item in rejected)
        or len(rejected) != len({item["slot_id"] for item in rejected})
        or any((item["slot_id"], item["voice_id"]) not in state_identity for item in rejected)
    ):
        raise ValueError("Gate 4 rejected voice identity is stale")
    cursor = state["queue_cursor"]
    if cursor + len(rejected) > len(plan["fallback_voice_ids"]):
        raise ValueError("insufficient fallback voices for Gate 4 replacement")

    replacements = []
    for offset, row in enumerate(rejected):
        slot = next(item for item in state["slots"] if item["slot_id"] == row["slot_id"])
        fallback_index = len(plan["slots"]) + cursor + offset
        fallback_id = plan["fallback_voice_ids"][cursor + offset]
        attempt_id = _next_attempt_id(batch, slot["slot_id"])
        child = _fallback_child(
            batch, script_path, template_path, plan,
            next(item for item in plan["slots"] if item["slot_id"] == slot["slot_id"]),
            fallback_id, attempt_id,
        )
        replacements.append((slot["slot_id"], slot["candidate_index"], fallback_index, fallback_id, attempt_id, child))

    updated = json.loads(json.dumps(state))
    for slot_id, rejected_index, fallback_index, fallback_id, attempt_id, child in replacements:
        slot = next(item for item in updated["slots"] if item["slot_id"] == slot_id)
        _set_voice(updated, rejected_index, "human_rejected", decision["user_wording"])
        _set_voice(updated, fallback_index, "pending")
        slot.update({
            "candidate_index": fallback_index, "voice_id": fallback_id,
            "attempt_id": attempt_id,
            "child_job": str(child.relative_to(batch.resolve())),
            "music_bound": False,
        })
        _set_slot(slot, "pending")
    updated["queue_cursor"] = cursor + len(replacements)
    updated["status"] = "running"
    _write_state(state_path, updated)
    return updated, True


def run_multi_voice(
    batch_job_dir: Path, music_library: Path | None = None,
) -> dict:
    """Run one candidate at a time; only known technical failures use fallbacks."""
    try:
        batch, plan_path, script_path, template_path, _ = _batch_paths(batch_job_dir)
        plan = _read_plan(plan_path)
        if not {"slots", "fallback_voice_ids", "voice_assets", "plan_sha256", "catalog_sha256"} <= plan.keys():
            raise ValueError("multi-voice plan is not ready")
        state_path = _state_path(batch)
        new_state = not state_path.exists()
        state = _read_state(state_path, plan, batch, script_path, template_path)
        if new_state:
            _write_state(state_path, state)
        decision_path = job_file(batch, "reviews/gate_04/decision.json")
        replacement_requested = (
            decision_path.exists()
            and _read_json_object(decision_path, "Gate 4 decision").get("decision")
            in {"rejected", "changes_requested"}
        )
        if (
            state["status"] == "completed"
            and _adoption_sources(batch) is not None
            and not replacement_requested
        ):
            errors = check_multi_voice(batch)
            return (
                _result(plan, state, status="completed")
                if not errors else _result(plan, state, status="blocked", reason="; ".join(errors))
            )
        music = _verify_music_library(music_library, plan)
        music_selection = _music_selection(plan["music"]["track_id"])
        _verify_batch_identity(
            batch, plan, script_path, template_path, state, music_selection,
        )
        state, replacement_requested = _apply_gate4_replacements(
            batch, plan, script_path, template_path, state_path, state,
        )
    except OSError as error:
        return _result(
            locals().get("plan"), locals().get("state"),
            status="environment_blocked", reason=str(error),
        )
    except Exception as error:
        if "state" in locals() and "state_path" in locals():
            return _block_failure(state_path, plan, state, None, error)
        return _result(
            locals().get("plan"), None, status="blocked", reason=str(error),
        )

    try:
        result = _run_batch(
            batch, plan, script_path, template_path, state_path, state,
            music_library, music, music_selection,
        )
        if replacement_requested and result["status"] == "completed":
            write_multi_voice_evidence(batch)
            decision_path = regular_file(
                job_file(batch, "reviews/gate_04/decision.json"), "Gate 4 decision",
            )
            archived = decision_path.with_name(
                f"decision.replaced-{sha256_file(decision_path)[:12]}.json"
            )
            if archived.exists() or archived.is_symlink():
                raise ValueError("Gate 4 decision archive already exists")
            decision_path.replace(archived)
            handoff = job_file(batch, "audio/audio_handoff.json")
            if handoff.exists() or handoff.is_symlink():
                regular_file(handoff, "multi-voice handoff").unlink()
            return dict(result, status="gate4_pending")
        return result
    except OSError as error:
        try:
            durable = _read_state(
                state_path, plan, batch, script_path, template_path,
            )
        except Exception:
            durable = None
        return _result(
            plan, durable, status="environment_blocked", reason=str(error),
        )




def _read_evidence_json(path: Path, label: str, errors: list[str]) -> dict | None:
    try:
        return _read_json_object(path, label)
    except (OSError, ValueError) as error:
        errors.append(f"{label}: {error}")
        return None


def _role_segment(script: dict, role: str) -> str:
    matches = [
        item.get("segment_id") for item in script.get("segments", [])
        if isinstance(item, dict)
        and item.get("role") == role
    ]
    if len(matches) != 1 or not isinstance(matches[0], str):
        raise ValueError(f"{role} role segment must exist exactly once")
    return matches[0]


def _formal_hashes(child: Path, prepared: dict, plan: dict) -> dict:
    prepared_hashes = prepared.get("prepared_sha256")
    if not isinstance(prepared_hashes, dict):
        raise ValueError("prepared narration state is missing formal hashes")
    actual = {}
    for name, expected in prepared_hashes.items():
        path = regular_file(job_file(child, f"audio/{name}"), f"formal asset {name}")
        actual[name] = sha256_file(path)
        if actual[name] != expected:
            label = "formal segment hash mismatch" if name.startswith("segments/") else "formal asset hash mismatch"
            raise ValueError(f"{label}: {name}")
    music_plan = regular_file(job_file(child, "audio/music_plan.json"), "formal music plan")
    return {
        "voice": actual["voice.wav"],
        "timings": actual["timings.json"],
        "word_timings": actual["word_timings.json"],
        "captions": actual["captions.srt"],
        "segments": [
            {"segment_id": name.removeprefix("segments/").removesuffix(".wav"), "sha256": digest}
            for name, digest in actual.items() if name.startswith("segments/")
        ],
        "music": plan["music"]["sha256"],
        "music_plan": sha256_file(music_plan),
    }


def _manual_review(word_items: list[dict]) -> dict:
    fields = (
        "word_index", "segment_id", "text", "start_us", "end_us", "confidence",
    )
    items = [
        {**{field: word[field] for field in fields}, "code": word["review_code"]}
        for word in word_items
        if word.get("review_status") == "manual_review_required"
    ]
    return {
        "status": "manual_review_required" if items else "not_required",
        "items": items,
    }


def _child_fact(batch: Path, plan: dict, slot: dict) -> dict:
    child = job_file(batch, slot["child_job"])
    label = slot["slot_id"]
    try:
        errors = [f"{label}: {error}" for error in check_audio(child)]
    except Exception as error:
        errors = [f"{label}: audio check failed: {error}"]
    documents = {}
    for name, relative in (
        ("script", "scripts/script.json"),
        ("timings", "audio/timings.json"),
        ("words", "audio/word_timings.json"),
        ("prepared", "audio/prepared/state.json"),
        ("music", "audio/music_plan.json"),
    ):
        documents[name] = _read_evidence_json(
            job_file(child, relative), f"{label} {relative}", errors,
        )
    if errors:
        return {"errors": errors}
    script, timings, words, prepared = (
        documents[name] for name in ("script", "timings", "words", "prepared")
    )
    try:
        product = _role_segment(script, "Product")
        cta = _role_segment(script, "CTA")
        _verify_built_music(child, {
            "track_id": plan["music"]["track_id"],
            "sha256": plan["music"]["sha256"],
        })
        formal = _formal_hashes(child, prepared, plan)
        segments = timings["segments"]
        word_items = words["words"]
        delivery = prepared["delivery"]
        level = prepared["level"]
        durations = [item["end_us"] - item["start_us"] for item in segments]
        gaps = [
            segments[index]["start_us"] - segments[index - 1]["end_us"]
            for index in range(1, len(segments))
        ]
        tail = timings["duration_us"] - segments[-1]["end_us"]
        if not word_items:
            raise ValueError("formal word timings contain no words")
    except (KeyError, OSError, TypeError, ValueError) as error:
        return {"errors": [f"{label}: {error}"]}
    planned = next(item for item in plan["slots"] if item["slot_id"] == slot["slot_id"])
    base = slot["child_job"] + "/audio"
    return {
        "errors": [],
        "row": {
            "slot_id": slot["slot_id"], "voice_id": slot["voice_id"],
            "profile": planned["profile"], "child_job": slot["child_job"],
            "audio_check": "valid", "speed": delivery["resolved_speed"],
            "attempts": delivery["attempts"],
            "timeline_wpm": delivery["required_timeline_wpm"],
            "articulation_wpm": delivery["measured_articulation_wpm"],
            "speech_durations_us": durations, "gaps_us": gaps, "tail_us": tail,
            "word_count": len(word_items),
            "min_word_confidence": min(item["confidence"] for item in word_items),
            "formal_export_allowed": words["formal_export_allowed"],
            "loudness_lufs": level["integrated_lufs"],
            "true_peak_db": level["true_peak_db"],
            "fingerprint": prepared["fingerprint"],
            "voice_asset_sha256": plan["voice_assets"][slot["voice_id"]],
            "manual_review": _manual_review(word_items),
            "formal_sha256": formal,
            "playback": {
                "full": f"{base}/voice.wav",
                "product": f"{base}/segments/{product}.wav",
                "cta": f"{base}/segments/{cta}.wav",
            },
        },
    }


def _expected_manual_review_acknowledgements(matrix: dict) -> list[dict]:
    return [
        {
            "slot_id": row["slot_id"], "voice_id": row["voice_id"],
            "word_index": item["word_index"], "code": item["code"], "heard": True,
        }
        for row in matrix["rows"]
        for item in row.get("manual_review", {}).get("items", [])
    ]


def _validate_manual_review_acknowledgements(decision: dict, matrix: dict) -> None:
    if decision.get("decision") != "approved":
        return
    expected = _expected_manual_review_acknowledgements(matrix)
    actual = decision.get("manual_review_acknowledgements")
    valid = (
        decision.get("version") == "1.1"
        and isinstance(actual, list)
        and len(actual) == len(expected)
        and all(item in actual for item in expected)
    ) if expected else actual in (None, [])
    if not valid:
        raise ValueError("Gate 4 manual review acknowledgements mismatch")


def _validate_decision(batch: Path, plan: dict, matrix: dict, errors: list[str]) -> None:
    try:
        path = job_file(batch, "reviews/gate_04/decision.json")
    except ValueError as error:
        errors.append(f"reviews/gate_04/decision.json: {error}")
        return
    if path.is_symlink():
        errors.append("reviews/gate_04/decision.json must be a regular file")
        return
    if not path.exists():
        return
    decision = _read_evidence_json(path, "reviews/gate_04/decision.json", errors)
    if decision is None:
        return
    if not schema_matches(decision, _schema("multi-voice-gate4-decision")):
        errors.append("invalid Gate 4 decision")
        return
    try:
        date.fromisoformat(decision["review_date"])
    except ValueError:
        errors.append("Gate 4 review date is invalid")
    if decision["target_count"] != plan["target_count"]:
        errors.append("Gate 4 target count mismatch")
    if decision["plan_sha256"] != plan["plan_sha256"]:
        errors.append("Gate 4 plan hash mismatch")
    try:
        matrix_path = regular_file(
            job_file(batch, "audio/technical_matrix.json"), "technical matrix",
        )
    except (OSError, ValueError) as error:
        errors.append(f"audio/technical_matrix.json: {error}")
    else:
        if decision["technical_matrix_sha256"] != sha256_file(matrix_path):
            errors.append("Gate 4 technical matrix hash mismatch")
        recorded = _read_evidence_json(matrix_path, "audio/technical_matrix.json", errors)
        if recorded is not None and recorded != matrix:
            errors.append("Gate 4 technical matrix does not match current facts")
    decision_slots = [item["slot_id"] for item in decision["voices"]]
    decision_voices = [item["voice_id"] for item in decision["voices"]]
    if (
        len(decision["voices"]) != plan["target_count"]
        or len(decision_slots) != len(set(decision_slots))
        or len(decision_voices) != len(set(decision_voices))
    ):
        errors.append("Gate 4 approved voice count or identity is invalid")
    current = {
        (row["slot_id"], row["voice_id"]): row["formal_sha256"]["voice"]
        for row in matrix["rows"]
    }
    approved = {(item["slot_id"], item["voice_id"]): item["voice_sha256"] for item in decision["voices"]}
    if set(approved) != set(current):
        errors.append("Gate 4 approved slot or voice mismatch")
    if any(current.get(identity) != digest for identity, digest in approved.items()):
        errors.append("Gate 4 approved voice hash mismatch")
    try:
        _validate_manual_review_acknowledgements(decision, matrix)
    except ValueError as error:
        errors.append(str(error))


def _validated_handoff_catalog(batch: Path, plan: dict) -> tuple[Path, dict]:
    """Use the verified global catalog or the single matching Job snapshot."""
    module = _catalog_module()
    global_path = regular_file(VOICE_CATALOG_PATH, "voice catalog")
    if sha256_file(global_path) == plan["catalog_sha256"]:
        return global_path, module.load_voice_catalog(global_path)
    inputs = job_file(batch, "inputs")
    if inputs.is_symlink() or not inputs.is_dir():
        raise ValueError("batch input identity changed")
    matches = []
    for candidate in sorted(inputs.iterdir()):
        if candidate.name.startswith("voice_catalog") and candidate.suffix == ".json":
            candidate = regular_file(candidate, "job-local voice catalog")
            if sha256_file(candidate) == plan["catalog_sha256"]:
                matches.append(candidate)
    if len(matches) != 1:
        raise ValueError("batch input identity changed")
    return matches[0], module.load_voice_catalog(matches[0])


def _collect_multi_voice_facts(batch_job_dir: Path, *, compare_generated: bool) -> tuple[dict | None, list[str]]:
    errors: list[str] = []
    try:
        batch, plan_path, script_path, template_path, candidate_path = _batch_paths(batch_job_dir)
        plan = _read_plan(plan_path)
    except (OSError, ValueError) as error:
        return None, [f"multi_voice_plan.json: {error}"]
    candidates = _read_evidence_json(candidate_path, "audio/candidate_voices.json", errors)
    try:
        state_path = _state_path(batch)
    except ValueError as error:
        errors.append(f"audio/batch_state.json: {error}")
        state_path = None
    state = (
        _read_evidence_json(state_path, "audio/batch_state.json", errors)
        if state_path is not None else None
    )
    if candidates is None or state is None:
        return None, errors
    try:
        if not schema_matches(candidates, _schema("candidate-voices")):
            raise ValueError("invalid candidate voice document")
        if candidates["language"] != plan["language"]:
            raise ValueError("candidate language does not match plan")
        load_voice_catalog, eligible_voices = _catalog_functions()
        catalog = load_voice_catalog(regular_file(VOICE_CATALOG_PATH, "voice catalog"))
        eligible = eligible_voices(
            catalog, language=plan["language"],
            excluded=set(plan["selection"]["excluded_voice_ids"]),
        )
        if candidates != _candidate_ledger(
            plan, eligible, plan["selection"]["excluded_voice_ids"],
        ):
            raise ValueError("candidate voice document does not match verified catalog")
        if not schema_matches(state, _schema("batch-state")) or not _state_matches_plan(state, plan):
            raise ValueError("batch input identity changed")
        if state["batch_id"] != plan["plan_sha256"]:
            raise ValueError("batch input identity changed")
        selection = _music_selection(plan["music"]["track_id"])
        _verify_batch_identity(batch, plan, script_path, template_path, state, selection)
    except (OSError, ValueError) as error:
        return None, errors + [str(error)]
    completed = [slot for slot in state["slots"] if slot["status"] == "completed"]
    if state["status"] != "completed":
        errors.append("batch state is not completed")
    if len(completed) != plan["target_count"]:
        errors.append(
            f"successful slot count must equal target_count: {len(completed)} != {plan['target_count']}"
        )
    rows = []
    for slot in completed:
        try:
            fact = _child_fact(batch, plan, slot)
        except (OSError, ValueError) as error:
            fact = {"errors": [f"{slot['slot_id']}: {error}"]}
        errors.extend(fact["errors"])
        if "row" in fact:
            rows.append(fact["row"])
    matrix = {
        "version": "1.1", "plan_sha256": plan["plan_sha256"],
        "target_count": plan["target_count"], "gate4_status": "gate4_pending",
        "rows": rows,
        "failed_attempts": [
            {"voice_id": voice["voice_id"], "reason": voice.get("reason", "technical failure")}
            for voice in state["voices"] if voice["status"] == "failed"
        ],
    }
    if rows and not schema_matches(matrix, _schema("technical-matrix")):
        errors.append("invalid technical matrix facts")
    if compare_generated:
        try:
            matrix_path = job_file(batch, "audio/technical_matrix.json")
            if matrix_path.exists() or matrix_path.is_symlink():
                recorded = _read_evidence_json(matrix_path, "audio/technical_matrix.json", errors)
                if recorded is not None and recorded != matrix:
                    errors.append("technical matrix is stale")
        except ValueError as error:
            errors.append(f"audio/technical_matrix.json: {error}")
        try:
            review_path = job_file(batch, "reviews/gate_04/index.html")
            if review_path.exists() or review_path.is_symlink():
                try:
                    if regular_file(review_path, "Gate 4 review page").read_text(encoding="utf-8") != _review_html(matrix):
                        errors.append("Gate 4 review page is stale")
                except (OSError, UnicodeError, ValueError) as error:
                    errors.append(f"reviews/gate_04/index.html: {error}")
        except ValueError as error:
            errors.append(f"reviews/gate_04/index.html: {error}")
        _validate_decision(batch, plan, matrix, errors)
    return {"batch": batch, "technical_matrix": matrix}, errors


def check_multi_voice(batch_job_dir: Path) -> list[str]:
    """Read only: validate every completed child and current Gate 4 bindings."""
    _, errors = _collect_multi_voice_facts(batch_job_dir, compare_generated=True)
    return errors


def _review_html(matrix: dict) -> str:
    rows = []
    for row in matrix["rows"]:
        links = " ".join(
            f'<label>{label}<audio controls preload="none" src="../../{html.escape(path, quote=True)}"></audio></label>'
            for label, path in (("Full", row["playback"]["full"]), ("Product", row["playback"]["product"]), ("CTA", row["playback"]["cta"]))
        )
        rows.append(
            "<tr>" + "".join((
                f"<td>{html.escape(row['slot_id'])}</td>",
                f"<td>{html.escape(row['voice_id'])}</td>",
                f"<td>{html.escape(row['profile'])}</td>",
                f"<td>{links}</td>",
            )) + "</tr>"
        )
    review_sections = []
    for code, title in (
        ("es_short_function_word_low_confidence", "功能词低分人工复核"),
        ("gypsophila_pronunciation", "品牌发音人工复核"),
    ):
        items = []
        for row in matrix["rows"]:
            for item in row.get("manual_review", {}).get("items", []):
                if item["code"] != code:
                    continue
                segment = f'{row["child_job"]}/audio/segments/{item["segment_id"]}.wav'
                items.append(
                    f'<li>{html.escape(row["slot_id"])} / {html.escape(row["voice_id"])}: '
                    f'{html.escape(item["text"])} / {html.escape(item["segment_id"])} / '
                    f'{item["start_us"] / 1_000_000:.3f}-{item["end_us"] / 1_000_000:.3f}s '
                    f'({item["confidence"]:.3f})'
                    f'<audio controls preload="none" src="../../{html.escape(segment, quote=True)}"></audio></li>'
                )
        review_sections.append(
            f"<section><h2>{title}</h2>" + (
                "<ul>" + "".join(items) + "</ul>" if items else "<p>无待复核项</p>"
            ) + "</section>"
        )
    return (
        "<!doctype html>\n<meta charset=\"utf-8\">\n<title>Gate 4 多音色听审</title>\n"
        "<h1>Gate 4 多音色听审</h1>\n<table><thead><tr><th>Slot</th><th>Voice</th><th>Profile</th><th>试听</th></tr></thead><tbody>\n"
        + "\n".join(rows) + "\n</tbody></table>\n" + "\n".join(review_sections) + "\n"
    )


def _publish_evidence_group(
    staging: Path, destinations: list[tuple[Path, Path]], replace=None,
) -> None:
    replace = replace or (lambda source, target: source.replace(target))
    entries = []
    try:
        for index, (source, destination) in enumerate(destinations):
            if destination.is_symlink():
                raise ValueError(f"evidence destination must be a regular file: {destination.name}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            backup = staging / f".backup_{index}"
            had_old = destination.exists()
            if had_old:
                regular_file(destination, "evidence destination")
                replace(destination, backup)
            entries.append((destination, backup, had_old, False))
            replace(source, destination)
            entries[-1] = (destination, backup, had_old, True)
    except Exception:
        for destination, backup, had_old, published in reversed(entries):
            if published and destination.exists():
                destination.unlink()
            if had_old and backup.exists():
                replace(backup, destination)
        raise


def write_multi_voice_evidence(batch_job_dir: Path) -> dict:
    """Write reproducible technical evidence; never create a human decision."""
    facts, errors = _collect_multi_voice_facts(batch_job_dir, compare_generated=False)
    if errors or facts is None:
        raise ValueError("; ".join(errors))
    batch, matrix = facts["batch"], facts["technical_matrix"]
    if len(matrix["rows"]) != matrix["target_count"]:
        raise ValueError("successful slot count must equal target_count")
    matrix_path = job_file(batch, "audio/technical_matrix.json")
    review_path = job_file(batch, "reviews/gate_04/index.html")
    with tempfile.TemporaryDirectory(prefix=".multi-voice-evidence-", dir=batch) as temporary:
        staging = Path(temporary)
        staged_matrix = staging / "technical_matrix.json"
        staged_review = staging / "index.html"
        atomic_write_json(staged_matrix, matrix)
        atomic_write_text(staged_review, _review_html(matrix))
        if _read_json_object(staged_matrix, "staged technical matrix") != matrix:
            raise ValueError("staged technical matrix mismatch")
        if staged_review.read_text(encoding="utf-8") != _review_html(matrix):
            raise ValueError("staged Gate 4 review mismatch")
        _publish_evidence_group(staging, [
            (staged_matrix, matrix_path), (staged_review, review_path),
        ])
    return {
        "status": matrix["gate4_status"],
        "technical_matrix": matrix,
        "technical_matrix_path": "audio/technical_matrix.json",
        "review_path": "reviews/gate_04/index.html",
    }


def _handoff_documents(batch: Path, handoff: dict) -> None:
    _, plan_path, script_path, template_path, candidate_path = _batch_paths(batch)
    plan = _read_plan(plan_path)
    state_path = _state_path(batch)
    matrix_path = regular_file(job_file(batch, "audio/technical_matrix.json"), "technical matrix")
    decision_path = regular_file(job_file(batch, "reviews/gate_04/decision.json"), "Gate 4 decision")
    candidates = _read_json_object(candidate_path, "candidate voices")
    state = _read_state(state_path, plan, batch, script_path, template_path)
    catalog_path, catalog = _validated_handoff_catalog(batch, plan)
    _verify_batch_identity(
        batch, plan, script_path, template_path, state,
        _music_selection(plan["music"]["track_id"]),
        catalog_path,
    )
    matrix = _read_json_object(matrix_path, "technical matrix")
    decision = _read_json_object(decision_path, "Gate 4 decision")
    _validate_manual_review_acknowledgements(decision, matrix)
    module = _catalog_module()
    module.validate_multi_voice_documents(
        catalog, plan=plan, candidates=candidates, batch_state=state,
        technical_matrix=matrix, decision=decision, decision_path=decision_path,
        technical_matrix_path=matrix_path, handoff=handoff,
        catalog_path=catalog_path, batch_job_dir=batch,
    )


def load_validated_audio_handoff(batch_job_dir: Path) -> dict:
    """Load one ready Legacy handoff only after revalidating every current asset."""
    batch = Path(batch_job_dir)
    try:
        path = regular_file(job_file(batch, "audio/audio_handoff.json"), "multi-voice handoff")
        handoff = _read_json_object(path, "multi-voice handoff")
        _handoff_documents(batch, handoff)
    except (OSError, ValueError) as error:
        raise ValueError(f"multi-voice handoff: {error}") from error
    return handoff


def build_audio_handoff(batch_job_dir: Path) -> dict:
    """Atomically publish only the current, complete, human-approved voice batch."""
    facts, errors = _collect_multi_voice_facts(batch_job_dir, compare_generated=True)
    if errors or facts is None:
        raise ValueError("; ".join(errors))
    batch, matrix = facts["batch"], facts["technical_matrix"]
    plan = _read_plan(regular_file(job_file(batch, "audio/multi_voice_plan.json"), "multi-voice plan"))
    matrix_path = regular_file(job_file(batch, "audio/technical_matrix.json"), "technical matrix")
    decision_path = regular_file(job_file(batch, "reviews/gate_04/decision.json"), "Gate 4 decision")
    assets = []
    for row in matrix["rows"]:
        base = row["child_job"] + "/audio"
        assets.append({
            "slot_id": row["slot_id"], "voice_id": row["voice_id"],
            "voice_path": f"{base}/voice.wav", "voice_sha256": row["formal_sha256"]["voice"],
            "timings_path": f"{base}/timings.json", "timings_sha256": row["formal_sha256"]["timings"],
            "word_timings_path": f"{base}/word_timings.json",
            "word_timings_sha256": row["formal_sha256"]["word_timings"],
        })
    handoff = {
        "version": "1.0", "status": "ready", "target_count": plan["target_count"],
        "plan_sha256": plan["plan_sha256"],
        "technical_matrix_sha256": sha256_file(matrix_path),
        "gate4_decision_sha256": sha256_file(decision_path), "assets": assets,
    }
    _handoff_documents(batch, handoff)
    destination = job_file(batch, "audio/audio_handoff.json")
    if destination.exists() or destination.is_symlink():
        regular_file(destination, "multi-voice handoff destination")
    atomic_write_json(destination, handoff)
    return handoff
