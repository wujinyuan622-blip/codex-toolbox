"""Strict, editor-native JianYing V2 packaging and persistence evidence."""

import copy
import hashlib
import json
import math
import re
from pathlib import Path

from .packaging_contract import (
    PORTABLE_CAPABILITIES,
    PORTABLE_OPERATION_KINDS,
    validate_packaged_timeline,
)


_PROFILE_KEYS = {
    "profile_id", "executable_version", "executable_sha256", "locale",
    "window_rect", "display_scale", "capabilities", "native_mappings",
    "selectors", "verification_tolerance", "profile_sha256", "evidence",
}
_SELECTORS = {
    "text_add", "text_editor", "caption_style_panel", "image_import",
    "sticker_track", "inspector_transform", "keyframe_add", "speed_input",
    "transition_search", "transition_apply", "effect_search", "effect_apply",
    "audio_fade_in", "audio_fade_out", "save_marker", "app_close",
    "app_launch_identity", "property_readback",
}
_OPERATION_CLASSES = {
    capability: kind
    for kind, capability in PORTABLE_OPERATION_KINDS.items()
}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_SNAPSHOT_KEYS = {
    "executable_sha256", "profile_sha256", "manifest_sha256",
    "initial_readback", "first_save", "first_exit",
    "first_reopen_readback", "mutation_requests", "second_save",
    "second_exit", "second_reopen_readback",
}


def _canonical_hash(value: dict) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _sha256(value) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _finite(value) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _concrete(value) -> bool:
    if isinstance(value, str):
        lowered = value.casefold()
        return (
            bool(value.strip())
            and "calibrate" not in lowered
            and "unknown" not in lowered
            and "unavailable" not in lowered
            and "*" not in value
            and "?" not in value
        )
    if isinstance(value, dict):
        return bool(value) and all(
            isinstance(key, str) and _concrete(key) and _concrete(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return bool(value) and all(_concrete(item) for item in value)
    return _finite(value)


def _profile_error(field: str) -> None:
    raise ValueError(f"invalid JianYing profile: {field}")


def verify_jianying_profile(profile: dict) -> None:
    """Reject any profile that is not the calibrated JianYing 10.7 identity."""
    if not isinstance(profile, dict) or set(profile) != _PROFILE_KEYS:
        _profile_error("exact keys")
    if profile["profile_id"] != "windows-jianying-runtime-profile":
        _profile_error("profile_id")
    if profile["executable_version"] != "10.7":
        _profile_error("executable_version")
    if profile["locale"] != "zh-CN":
        _profile_error("locale")
    if not _sha256(profile["executable_sha256"]):
        _profile_error("executable_sha256")
    rect = profile["window_rect"]
    if (
        not isinstance(rect, list)
        or len(rect) != 4
        or not all(_finite(value) and isinstance(value, int) for value in rect)
        or rect[2] <= rect[0]
        or rect[3] <= rect[1]
    ):
        _profile_error("window_rect")
    if not _finite(profile["display_scale"]) or profile["display_scale"] <= 0:
        _profile_error("display_scale")
    capabilities = profile["capabilities"]
    if not isinstance(capabilities, dict) or set(capabilities) != set(PORTABLE_CAPABILITIES):
        _profile_error("capabilities")
    for capability in PORTABLE_CAPABILITIES:
        if capabilities[capability] != "verified_native":
            _profile_error(capability)
    mappings = profile["native_mappings"]
    if (
        not isinstance(mappings, dict)
        or set(mappings) != set(PORTABLE_CAPABILITIES)
        or any(
            not isinstance(mapping, dict) or not _concrete(mapping)
            for mapping in mappings.values()
        )
    ):
        _profile_error("native_mappings")
    selectors = profile["selectors"]
    if not isinstance(selectors, dict):
        _profile_error("selectors")
    missing = _SELECTORS - set(selectors)
    if missing:
        _profile_error(sorted(missing)[0])
    if set(selectors) != _SELECTORS:
        _profile_error("selectors")
    for name, selector in selectors.items():
        if not isinstance(selector, dict) or not _concrete(selector):
            _profile_error(name)
    tolerance = profile["verification_tolerance"]
    if (
        not isinstance(tolerance, dict)
        or set(tolerance) != {"timing_us"}
        or not _finite(tolerance["timing_us"])
        or not isinstance(tolerance["timing_us"], int)
        or not 0 <= tolerance["timing_us"] <= 50_000
    ):
        _profile_error("verification_tolerance")
    evidence = profile["evidence"]
    if (
        not isinstance(evidence, dict)
        or not evidence
        or any(
            not isinstance(name, str) or not name or not _sha256(digest)
            for name, digest in evidence.items()
        )
    ):
        _profile_error("evidence")
    unsigned = {
        key: value for key, value in profile.items()
        if key != "profile_sha256"
    }
    if profile["profile_sha256"] != _canonical_hash(unsigned):
        _profile_error("profile_sha256")


def _segment_ref(track: dict, segment: dict) -> str:
    return f"{track['track_id']}:{segment['segment_id']}"


def _segment_element(track: dict, segment: dict) -> dict:
    return {
        "ref": _segment_ref(track, segment),
        "element_type": segment.get("asset_kind", track["type"]),
        "track": track["track_id"],
        "timing": copy.deepcopy(segment["timeline_range"]),
        "properties": copy.deepcopy(segment),
    }


def _timed_element(kind: str, operation: dict) -> dict:
    return {
        "ref": f"{kind}:{operation['operation_id']}",
        "element_type": kind,
        "track": f"{kind}s",
        "timing": {
            "start_us": operation["start_us"],
            "end_us": operation["end_us"],
        },
        "properties": copy.deepcopy(operation),
    }


def _operation(
    profile: dict,
    capability: str,
    target_ref: str,
    operation_id: str,
    parameters: dict,
) -> dict:
    return {
        "operation_id": operation_id,
        "operation_class": _OPERATION_CLASSES[capability],
        "capability": capability,
        "mapping": copy.deepcopy(profile["native_mappings"][capability]),
        "target_ref": target_ref,
        "parameters": parameters,
    }


def _segment_operations(track: dict, segment: dict, profile: dict) -> list[dict]:
    ref = _segment_ref(track, segment)
    segment_id = segment["segment_id"]
    operations = []
    if segment.get("asset_kind") == "text":
        capability = (
            "caption.basic_style"
            if track["type"] == "caption"
            else "text.basic"
        )
        parameters = {
            "text": segment["text"],
            "style_preset": segment["style_preset"],
            "timeline_range": copy.deepcopy(segment["timeline_range"]),
            "opacity": segment["opacity"],
            "transform": copy.deepcopy(segment["transform"]),
        }
        operations.append(_operation(
            profile, capability, ref, f"{segment_id}:{capability}", parameters,
        ))
    if segment.get("asset_kind") == "image":
        parameters = {
            "asset_path": segment.get(
                "asset_path", segment["provenance"]["source_id"],
            ),
            "timeline_range": copy.deepcopy(segment["timeline_range"]),
            "opacity": segment["opacity"],
            "transform": copy.deepcopy(segment["transform"]),
        }
        operations.append(_operation(
            profile, "sticker.image", ref,
            f"{segment_id}:sticker.image", parameters,
        ))
    keyframes = segment.get("keyframes", [])
    transform_frames = [
        copy.deepcopy(frame)
        for frame in keyframes
        if frame["property"] != "volume"
    ]
    volume_frames = [
        {"offset_us": frame["offset_us"], "value": frame["value"]}
        for frame in keyframes
        if frame["property"] == "volume"
    ]
    if transform_frames:
        operations.append(_operation(
            profile, "keyframe.transform", ref,
            f"{segment_id}:keyframe.transform",
            {"keyframes": transform_frames},
        ))
    if "speed" in segment and segment["speed"] != 1:
        operations.append(_operation(
            profile, "speed.constant", ref,
            f"{segment_id}:speed.constant", {"speed": segment["speed"]},
        ))
    if volume_frames:
        operations.append(_operation(
            profile, "audio.fade", ref,
            f"{segment_id}:audio.fade",
            {"base_volume": segment["volume"], "keyframes": volume_frames},
        ))
    return operations


def _mutation_for(operation: dict, elements: list[dict]) -> dict:
    target = next(
        element for element in elements
        if element["ref"] == operation["target_ref"]
    )
    operation_class = operation["operation_class"]
    if operation_class == "text":
        path = ["properties", "text"]
        before = target["properties"]["text"]
        after = f"{before} [verification]"
    elif operation_class == "caption":
        path = ["properties", "style_preset"]
        before = target["properties"]["style_preset"]
        after = f"{before}.verification"
    elif operation_class == "image":
        path = ["properties", "opacity"]
        before = target["properties"]["opacity"]
        after = 0.5 if before != 0.5 else 0.75
    elif operation_class == "keyframe":
        index = next(
            index for index, frame in enumerate(target["properties"]["keyframes"])
            if frame["property"] != "volume"
        )
        path = ["properties", "keyframes", index, "value"]
        before = target["properties"]["keyframes"][index]["value"]
        after = before + 0.125
    elif operation_class == "speed":
        path = ["properties", "speed"]
        before = target["properties"]["speed"]
        after = before + 0.125
    elif operation_class in {"transition", "effect"}:
        path = ["properties", "preset"]
        before = target["properties"]["preset"]
        after = f"{before}.verification"
    else:
        index = next(
            index for index, frame in enumerate(target["properties"]["keyframes"])
            if frame["property"] == "volume"
        )
        path = ["properties", "keyframes", index, "value"]
        before = target["properties"]["keyframes"][index]["value"]
        after = 1.0 if before != 1.0 else 0.0
    return {
        "operation_class": operation_class,
        "capability": operation["capability"],
        "target_ref": operation["target_ref"],
        "property_path": path,
        "before": before,
        "after": after,
    }


def _set_path(value: dict, path: list, replacement) -> None:
    target = value
    for component in path[:-1]:
        target = target[component]
    target[path[-1]] = replacement


def _media_references(packaged: dict) -> list[str]:
    references = set()
    for track in packaged["tracks"]:
        for segment in track["segments"]:
            if segment.get("asset_kind") == "text":
                continue
            path = segment.get(
                "asset_path", segment.get("provenance", {}).get("source_id"),
            )
            if isinstance(path, str):
                references.add(path)
    return sorted(references)


def jianying_packaging_manifest(
    packaged: dict, job_dir: Path, profile: dict,
) -> dict:
    """Translate a canonical V2 timeline without rendering or flattening it."""
    validate_packaged_timeline(packaged)
    verify_jianying_profile(profile)
    operations = []
    expected_readback = []
    for track in packaged["tracks"]:
        for segment in track["segments"]:
            expected_readback.append(_segment_element(track, segment))
            if "asset_kind" in segment:
                operations.extend(_segment_operations(track, segment, profile))
    for kind, capability in (
        ("transition", "transition.crossfade"),
        ("effect", "effect.video_preset"),
    ):
        for item in packaged[f"{kind}s"]:
            target_ref = f"{kind}:{item['operation_id']}"
            expected_readback.append(_timed_element(kind, item))
            operations.append(_operation(
                profile, capability, target_ref, item["operation_id"], {
                    "preset": item["preset"],
                    "start_us": item["start_us"],
                    "end_us": item["end_us"],
                },
            ))
    refs = [element["ref"] for element in expected_readback]
    if len(refs) != len(set(refs)):
        raise ValueError("duplicate element ref")
    required = set(packaged["required_capabilities"])
    needed = {operation["capability"] for operation in operations}
    if "audio.fade" in required and "audio.fade" not in needed:
        raise ValueError("audio.fade parameters are missing")
    if needed != required:
        raise ValueError("required_capabilities do not match native operations")
    first_by_class = {}
    for operation in operations:
        first_by_class.setdefault(operation["operation_class"], operation)
    expected_mutations = [
        _mutation_for(operation, expected_readback)
        for operation in first_by_class.values()
    ]
    expected_mutated_readback = copy.deepcopy(expected_readback)
    by_ref = {
        element["ref"]: element
        for element in expected_mutated_readback
    }
    for mutation in expected_mutations:
        _set_path(
            by_ref[mutation["target_ref"]],
            mutation["property_path"],
            mutation["after"],
        )
    manifest = {
        "schema_version": "2",
        "job_dir": str(Path(job_dir)),
        "video_id": packaged["video_id"],
        "parent_timeline_sha256": packaged["parent_timeline_sha256"],
        "profile_id": profile["profile_id"],
        "executable_version": profile["executable_version"],
        "executable_sha256": profile["executable_sha256"],
        "profile_sha256": profile["profile_sha256"],
        "verification_tolerance": copy.deepcopy(
            profile["verification_tolerance"],
        ),
        "save_marker_selector": copy.deepcopy(
            profile["selectors"]["save_marker"],
        ),
        "required_capabilities": sorted(required),
        "tracks": copy.deepcopy(packaged["tracks"]),
        "transitions": copy.deepcopy(packaged["transitions"]),
        "effects": copy.deepcopy(packaged["effects"]),
        "media_references": _media_references(packaged),
        "operations": operations,
        "operation_classes": sorted(first_by_class),
        "expected_readback": expected_readback,
        "expected_mutations": expected_mutations,
        "expected_mutated_readback": expected_mutated_readback,
    }
    manifest["manifest_sha256"] = _canonical_hash(manifest)
    return manifest


def _launch_identity(value, manifest: dict):
    if not isinstance(value, dict) or set(value) != {
        "process_id", "profile_id", "executable_version",
        "executable_sha256",
    }:
        return None
    process_id = value["process_id"]
    if (
        not isinstance(process_id, int)
        or isinstance(process_id, bool)
        or process_id <= 0
        or value["profile_id"] != manifest["profile_id"]
        or value["executable_version"] != manifest["executable_version"]
        or value["executable_sha256"] != manifest["executable_sha256"]
    ):
        return None
    return process_id


def _readback(
    value, manifest: dict, expected_elements: list[dict],
):
    if not isinstance(value, dict) or set(value) != {
        "launch_identity", "manifest_sha256", "profile_sha256", "elements",
    }:
        return None
    if (
        value["manifest_sha256"] != manifest["manifest_sha256"]
        or value["profile_sha256"] != manifest["profile_sha256"]
        or value["elements"] != expected_elements
    ):
        return None
    return _launch_identity(value["launch_identity"], manifest)


def _save_marker(value, manifest: dict) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == {"marker_selector", "evidence_sha256"}
        and value["marker_selector"] == manifest["save_marker_selector"]
        and _sha256(value["evidence_sha256"])
    )


def _exit_record(value, process_id: int, manifest: dict) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == {
            "process_id", "exit_code", "executable_sha256",
        }
        and value["process_id"] == process_id
        and isinstance(value["exit_code"], int)
        and not isinstance(value["exit_code"], bool)
        and value["exit_code"] == 0
        and value["executable_sha256"] == manifest["executable_sha256"]
    )


def packaging_snapshot_matches(manifest: dict, snapshot: dict) -> bool:
    """Verify exact staged save, exit, relaunch, mutation and readback records."""
    if not isinstance(manifest, dict) or not isinstance(snapshot, dict):
        return False
    unsigned = {
        key: value
        for key, value in manifest.items()
        if key != "manifest_sha256"
    }
    if manifest.get("manifest_sha256") != _canonical_hash(unsigned):
        return False
    if set(snapshot) != _SNAPSHOT_KEYS:
        return False
    if any(
        snapshot[field] != manifest[field]
        for field in (
            "executable_sha256", "profile_sha256", "manifest_sha256",
        )
    ):
        return False
    initial_process = _readback(
        snapshot["initial_readback"],
        manifest,
        manifest.get("expected_readback"),
    )
    first_reopen_process = _readback(
        snapshot["first_reopen_readback"],
        manifest,
        manifest.get("expected_readback"),
    )
    second_reopen_process = _readback(
        snapshot["second_reopen_readback"],
        manifest,
        manifest.get("expected_mutated_readback"),
    )
    expected_mutations = manifest.get("expected_mutations")
    return (
        initial_process is not None
        and first_reopen_process is not None
        and second_reopen_process is not None
        and len({
            initial_process, first_reopen_process, second_reopen_process,
        }) == 3
        and _save_marker(snapshot["first_save"], manifest)
        and _exit_record(
            snapshot["first_exit"], initial_process, manifest,
        )
        and snapshot["mutation_requests"] == expected_mutations
        and isinstance(expected_mutations, list)
        and bool(expected_mutations)
        and {
            item.get("operation_class")
            for item in expected_mutations
            if isinstance(item, dict)
        } == set(manifest.get("operation_classes", ()))
        and _save_marker(snapshot["second_save"], manifest)
        and snapshot["first_save"]["evidence_sha256"]
        != snapshot["second_save"]["evidence_sha256"]
        and _exit_record(
            snapshot["second_exit"], first_reopen_process, manifest,
        )
        and manifest.get("expected_mutated_readback")
        != manifest.get("expected_readback")
    )
