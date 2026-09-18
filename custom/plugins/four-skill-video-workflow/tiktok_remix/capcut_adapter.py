"""Translate a portable packaged timeline into a version-locked CapCut spec."""

import json
import hashlib
import math
import re
import subprocess
from pathlib import Path

from .packaging_contract import PORTABLE_CAPABILITIES, validate_packaged_timeline


REQUIRED_PROFILE_KEYS = {
    "profile_id", "app_version", "adapter_version", "template_sha256",
    "capabilities", "mappings", "evidence",
}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_EDITOR_STATUSES = {"unknown", "unsupported", "implemented_unverified", "verified_native"}
_KEYFRAME_PROPERTIES = {"x", "y", "scale_x", "scale_y", "rotation_deg", "opacity", "volume"}
CORE_LOGICAL_TRACKS = (
    "main_video", "caption_motion", "dynamic_packaging", "voiceover", "bgm", "sfx",
)
TRANSITION_NATIVE_STATUS = "not_verified_native"
TRANSITION_SCOPE_CONSTRAINTS = ["transition_motion_excluded_from_native_gate"]


def capcut_transition_scope(handoff: dict) -> dict:
    """Recompute the closed native-transition review scope from current handoff variants."""
    variants = handoff.get("variants") if isinstance(handoff, dict) else None
    if not isinstance(variants, list) or len(variants) != 5:
        raise ValueError("invalid CapCut transition scope")
    statuses = [
        item.get("transition_motion", {}).get("native_verification_status")
        if isinstance(item, dict) and isinstance(item.get("transition_motion"), dict)
        else None
        for item in variants
    ]
    if statuses != [TRANSITION_NATIVE_STATUS] * 5:
        raise ValueError("invalid CapCut transition scope")
    return {
        "transition_native_status": TRANSITION_NATIVE_STATUS,
        "scope_constraints": list(TRANSITION_SCOPE_CONSTRAINTS),
    }


def _preview_only_caption_groups(segments: list[dict]) -> list[dict]:
    """Legacy proportional captions for the unverified CapCut preview only."""
    groups = []
    for segment in segments:
        words = segment.get("text", "").split()
        if not words:
            raise ValueError("invalid preview-only caption segment")
        for offset in range(0, len(words), 4):
            duration = segment["end_us"] - segment["start_us"]
            groups.append({
                "text": " ".join(words[offset:offset + 4]),
                "start_us": segment["start_us"] + round(duration * offset / len(words)),
                "end_us": segment["start_us"] + round(
                    duration * min(offset + 4, len(words)) / len(words),
                ),
            })
    return groups


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def capcut_template_sha256(path: Path) -> str:
    root = Path(path).resolve(strict=True)
    if not root.is_dir() or root.is_symlink():
        raise ValueError("invalid CapCut blank template")
    rows = []
    for item in sorted(root.rglob("*")):
        if item.is_symlink():
            raise ValueError("invalid CapCut blank template")
        if item.is_file():
            rows.append([item.relative_to(root).as_posix(), _file_sha256(item)])
    if not rows:
        raise ValueError("invalid CapCut blank template")
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def capcut_runtime_identity(requested_path: Path, node_path: Path) -> dict:
    requested, node = Path(requested_path), Path(node_path)
    try:
        resolved, resolved_node = requested.resolve(strict=True), node.resolve(strict=True)
    except OSError as error:
        raise ValueError("CapCut runtime unavailable") from error
    if not resolved.is_file() or not resolved_node.is_file():
        raise ValueError("CapCut runtime unavailable")
    result = subprocess.run(
        [str(requested), "--version"], capture_output=True, text=True,
        timeout=30, check=False,
    )
    node_result = subprocess.run(
        [str(node), "--version"], capture_output=True, text=True,
        timeout=30, check=False,
    )
    if result.returncode or result.stdout.strip() != "0.15.0" or node_result.returncode:
        raise ValueError("CapCut runtime version mismatch")
    return {
        "requested_path": str(requested), "resolved_path": str(resolved),
        "version": "0.15.0", "sha256": _file_sha256(resolved),
        "node_path": str(node), "node_resolved_path": str(resolved_node),
        "node_version": node_result.stdout.strip(), "node_sha256": _file_sha256(resolved_node),
    }


def calibrate_capcut_profile(
    app_version: str,
    template_path: Path,
    runtime_path: Path,
    node_path: Path,
    drafts_root: Path,
) -> dict:
    if app_version != "9.1.0":
        raise ValueError("unsupported CapCut app version")
    template, drafts = Path(template_path).resolve(strict=True), Path(drafts_root).resolve(strict=True)
    if template.parent != drafts or not drafts.is_dir():
        raise ValueError("blank template must belong to CapCut drafts root")
    return {
        "version": "1.0", "required_targets": ["capcut"],
        "optional_tracks": ["dedup_visual", "sticker"],
        "app": {"bundle_id": "com.lemon.lvoverseas", "version": app_version},
        "template": {"path": str(template), "sha256": capcut_template_sha256(template)},
        "runtime": capcut_runtime_identity(runtime_path, node_path),
        "drafts_root": str(drafts), "draft_name_prefix": "shampoo_v2",
    }


def _invalid_profile() -> None:
    raise ValueError("invalid CapCut profile")


def _sha256(value) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def verify_capcut_profile(profile: dict) -> None:
    """Reject anything except a fully specified, version-locked profile."""
    if not isinstance(profile, dict) or set(profile) != REQUIRED_PROFILE_KEYS:
        _invalid_profile()
    if (
        profile["profile_id"] != "macos-capcut-9.1"
        or profile["app_version"] != "9.1"
        or profile["adapter_version"] != "0.15.0"
        or not _sha256(profile["template_sha256"])
    ):
        _invalid_profile()
    capabilities = profile["capabilities"]
    if (
        not isinstance(capabilities, dict)
        or set(capabilities) != set(PORTABLE_CAPABILITIES)
        or not all(status in _EDITOR_STATUSES for status in capabilities.values())
    ):
        _invalid_profile()
    mappings = profile["mappings"]
    if (
        not isinstance(mappings, dict)
        or set(mappings) != set(PORTABLE_CAPABILITIES)
        or not all(isinstance(value, str) and value and "*" not in value for value in mappings.values())
    ):
        _invalid_profile()
    evidence = profile["evidence"]
    if (
        not isinstance(evidence, dict)
        or not evidence
        or not all(isinstance(name, str) and name and _sha256(value) for name, value in evidence.items())
    ):
        _invalid_profile()


def capcut_capabilities(profile: dict) -> dict[str, str]:
    verify_capcut_profile(profile)
    return dict(profile["capabilities"])


def _job_asset(job_root: Path, value) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError("CapCut media path must be job-contained")
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("CapCut media path must be job-contained")
    path = (job_root / relative).resolve()
    try:
        path.relative_to(job_root)
    except ValueError as error:
        raise ValueError("CapCut media path must be job-contained") from error
    if not path.is_file():
        raise ValueError("CapCut media asset is missing")
    return str(path)


def _segment_asset(segment: dict, job_root: Path) -> str:
    value = segment.get("asset_path")
    if value is None:
        value = segment.get("provenance", {}).get("source_id")
    if isinstance(value, str) and not (job_root / value).is_file():
        try:
            materials = json.loads(
                (
                    job_root / "materials" / "materials.json"
                ).read_text(encoding="utf-8"),
            )
        except (OSError, json.JSONDecodeError):
            materials = {}
        matches = [
            clip.get("file")
            for clip in materials.get("clips", [])
            if isinstance(clip, dict) and clip.get("clip_id") == value
        ]
        if len(matches) == 1:
            value = matches[0]
    return _job_asset(job_root, value)


def _keyframe_operations(ref: str, keyframes: list[dict], mapping_id: str) -> list[dict]:
    transform, volume, scales = [], [], {}
    for keyframe in keyframes:
        property_name = keyframe["property"]
        if property_name not in _KEYFRAME_PROPERTIES or not _finite(keyframe["value"]):
            raise ValueError("invalid CapCut keyframe")
        if property_name == "volume":
            volume.append({"offset_us": keyframe["offset_us"], "value": float(keyframe["value"])})
        elif property_name in {"scale_x", "scale_y"}:
            scales.setdefault(keyframe["offset_us"], {})[property_name] = keyframe["value"]
        else:
            native_property = {"rotation_deg": "rotation", "opacity": "alpha"}[property_name] if property_name in {"rotation_deg", "opacity"} else property_name
            transform.append({
                "offset_us": keyframe["offset_us"], "property": native_property,
                "value": float(keyframe["value"]),
            })
    for offset_us, pair in scales.items():
        if set(pair) != {"scale_x", "scale_y"} or pair["scale_x"] != pair["scale_y"]:
            raise ValueError("CapCut keyframe scale must be uniform")
        transform.append({"offset_us": offset_us, "property": "scale", "value": float(pair["scale_x"])})
    transform.sort(key=lambda value: value["offset_us"])
    operations = []
    if transform:
        operation = {"op": "keyframe", "ref": ref, "mapping_id": mapping_id, "keyframes": transform}
        if any(value["property"] == "alpha" for value in transform):
            operation.update({
                "requires_export_verification": True,
                "verification_reason": "capcut_alpha_keyframe_render",
            })
        operations.append(operation)
    if volume:
        operations.append({"op": "audio-fade", "ref": ref, "mapping_id": mapping_id, "keyframes": volume})
    return operations


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _segment_item(track: dict, segment: dict, job_root: Path) -> dict:
    transform = segment["transform"]
    speed = segment.get("speed", 1)
    opacity = segment.get("opacity", 1)
    if (
        not all(_finite(value) for value in transform.values())
        or transform["scale_x"] != transform["scale_y"]
        or not _finite(speed)
        or not _finite(opacity)
    ):
        raise ValueError("invalid CapCut segment transform")
    ref = f"{track['track_id']}:{segment['segment_id']}"
    kind = segment.get("asset_kind")
    if kind is None:
        kind = "video" if track["type"] == "video" else "audio"
    item = {
        "ref": ref,
        "type": "image" if kind == "image" else "text" if kind == "text" else "audio" if kind == "audio" else "video",
        "source_range": dict(segment["source_range"]),
        "timeline_range": dict(segment["timeline_range"]),
        "volume": float(segment["volume"]),
        "speed": float(speed),
        "opacity": float(opacity),
        "transform": {
            "x": float(transform["x"]), "y": float(transform["y"]),
            "scale": float(transform["scale_x"]), "rotation": float(transform["rotation_deg"]),
        },
        "keyframes": list(segment.get("keyframes", [])),
        "provenance": dict(segment["provenance"]),
    }
    if kind == "text":
        item["text"] = segment["text"]
    else:
        item["path"] = _segment_asset(segment, job_root)
    return item


def _needed_capabilities(packaged: dict) -> set[str]:
    needed = set()
    for track in packaged["tracks"]:
        for segment in track["segments"]:
            asset_kind = segment.get("asset_kind")
            if asset_kind == "text":
                needed.add("caption.basic_style" if track["type"] == "caption" else "text.basic")
            elif asset_kind == "image":
                needed.add("sticker.image")
            if segment.get("speed", 1) != 1:
                needed.add("speed.constant")
            if any(frame["property"] != "volume" for frame in segment.get("keyframes", [])):
                needed.add("keyframe.transform")
            if any(frame["property"] == "volume" for frame in segment.get("keyframes", [])):
                needed.add("audio.fade")
    needed.update(operation["capability"] for operation in packaged["transitions"])
    needed.update(operation["capability"] for operation in packaged["effects"])
    return needed


def capcut_packaging_spec(packaged: dict, job_dir: Path, profile: dict) -> dict:
    """Return data for a later ``capcut-cli compile`` call without invoking it."""
    verify_capcut_profile(profile)
    validate_packaged_timeline(packaged)
    job_root = Path(job_dir).resolve()
    if not job_root.is_dir():
        raise ValueError("CapCut job directory is missing")
    required = set(packaged["required_capabilities"])
    needed = _needed_capabilities(packaged)
    if not needed <= required:
        raise ValueError("required_capabilities omit portable operations")
    for capability in sorted(required):
        if profile["capabilities"][capability] != "verified_native":
            raise ValueError(f"CapCut capability is not verified_native: {capability}")

    items, operations, audio_fades, refs = [], [], [], set()
    for track in packaged["tracks"]:
        for segment in track["segments"]:
            item = _segment_item(track, segment, job_root)
            if item["ref"] in refs:
                raise ValueError("duplicate CapCut item ref")
            refs.add(item["ref"])
            items.append(item)
            if segment.get("asset_kind") == "text":
                capability = "caption.basic_style" if track["type"] == "caption" else "text.basic"
                operations.append({
                    "op": "text-style", "ref": item["ref"], "style_preset": segment["style_preset"],
                    "mapping_id": profile["mappings"][capability],
                })
            keyframe_operations = _keyframe_operations(
                item["ref"], segment.get("keyframes", []), profile["mappings"]["keyframe.transform"]
            )
            for operation in keyframe_operations:
                if operation["op"] == "audio-fade":
                    operation["mapping_id"] = profile["mappings"]["audio.fade"]
                    audio_fades.append(operation)
                else:
                    operations.append(operation)
    for operation in packaged["transitions"]:
        operations.append({
            "op": "transition", "operation_id": operation["operation_id"],
            "mapping_id": profile["mappings"]["transition.crossfade"], "preset": operation["preset"],
            "start_us": operation["start_us"], "end_us": operation["end_us"],
        })
    for operation in packaged["effects"]:
        operations.append({
            "op": "effect", "operation_id": operation["operation_id"],
            "mapping_id": profile["mappings"]["effect.video_preset"], "preset": operation["preset"],
            "start_us": operation["start_us"], "end_us": operation["end_us"],
        })
    operations.extend(audio_fades)
    return {
        "command": "capcut-cli compile",
        "profile_id": profile["profile_id"],
        "app_version": profile["app_version"],
        "adapter_version": profile["adapter_version"],
        "template_sha256": profile["template_sha256"],
        "evidence": dict(profile["evidence"]),
        "items": items,
        "operations": operations,
    }


def _by_id(values: object, key: str, label: str) -> dict:
    if not isinstance(values, list):
        raise ValueError(f"invalid {label} manifest")
    result = {}
    for value in values:
        if not isinstance(value, dict) or not isinstance(value.get(key), str) or value[key] in result:
            raise ValueError(f"invalid {label} manifest")
        result[value[key]] = value
    return result


def _formal_profile(profile: dict) -> None:
    if (
        not isinstance(profile, dict)
        or profile.get("version") != "1.0"
        or profile.get("required_targets") != ["capcut"]
        or not isinstance(profile.get("optional_tracks", []), list)
        or any(value in CORE_LOGICAL_TRACKS for value in profile.get("optional_tracks", []))
    ):
        raise ValueError("invalid Mac CapCut profile")
    app, template, runtime = profile.get("app"), profile.get("template"), profile.get("runtime")
    if (
        not isinstance(app, dict)
        or app.get("bundle_id") != "com.lemon.lvoverseas"
        or app.get("version") != "9.1.0"
        or not isinstance(template, dict)
        or not isinstance(template.get("path"), str)
        or not _sha256(template.get("sha256"))
        or not isinstance(runtime, dict)
        or runtime.get("version") != "0.15.0"
        or not all(isinstance(runtime.get(key), str) and runtime[key] for key in ("requested_path", "resolved_path"))
        or not _sha256(runtime.get("sha256"))
    ):
        raise ValueError("invalid Mac CapCut profile")


def _formal_item(segment: dict, path: str, ref: str, *, photo: bool = False) -> dict:
    source, timeline = segment["source_range"], segment["timeline_range"]
    transform = segment["transform"]
    item = {
        "ref": ref,
        "path": path,
        "start": timeline["start_us"] / 1_000_000,
        "duration": (timeline["end_us"] - timeline["start_us"]) / 1_000_000,
        "sourceStart": source["start_us"] / 1_000_000,
        "volume": float(segment.get("volume", 1)),
        "scale": float(transform["scale_x"]),
        "rotation": float(transform["rotation_deg"]),
        "x": float(transform["x"]),
        "y": float(transform["y"]),
    }
    if photo:
        item["type"] = "photo"
    return item


def formal_capcut_packaging_spec(
    timeline: dict,
    packaging: dict,
    asset_manifest: dict,
    profile: dict,
    timings: dict,
    source_manifest: dict,
) -> dict:
    """Build the six-track logical contract and a native CapCut compile spec."""
    for layer in ("caption_motion", "dynamic_packaging"):
        if not isinstance(packaging.get(layer), dict) or packaging[layer].get("state") != "portable_verified":
            raise ValueError(f"{layer} is not portable_verified")
    transition = packaging.get("transition_motion")
    if not isinstance(transition, dict) or transition.get("state") != "portable_verified":
        raise ValueError("transition_motion is not portable_verified")
    if packaging.get("preview_mp4_capcut_main_track") is not False:
        raise ValueError("CapCut main track cannot use flattened preview")
    _formal_profile(profile)
    if (
        not isinstance(timeline, dict)
        or timeline.get("version") != "2.0"
        or not isinstance(timeline.get("tracks"), list)
        or not isinstance(timeline.get("duration_us"), int)
        or timeline["duration_us"] <= 0
        or not isinstance(timings, dict)
        or timings.get("version") != "2.0"
        or timings.get("duration_us") != timeline["duration_us"]
        or not isinstance(timings.get("segments"), list)
        or not timings["segments"]
    ):
        raise ValueError("invalid formal CapCut inputs")
    assets = _by_id(asset_manifest.get("assets"), "asset_id", "asset")
    sources = _by_id(source_manifest.get("sources"), "source_id", "source")
    tracks = {track.get("track_id"): track for track in timeline["tracks"] if isinstance(track, dict)}
    if len(tracks) != len(timeline["tracks"]):
        raise ValueError("invalid formal CapCut timeline")
    transition_decisions = []
    for decision in transition.get("decisions", []):
        if not isinstance(decision, dict) or decision.get("variant_id") != timeline.get("video_id"):
            continue
        if (
            not all(isinstance(decision.get(key), str) and decision[key] for key in (
                "transition_id", "anchor_id", "preset_id", "render_mode", "state",
            ))
            or not isinstance(decision.get("anchor_us"), int)
            or decision["anchor_us"] < 0
        ):
            raise ValueError("invalid transition motion binding")
        transition_decisions.append({
            key: decision[key] for key in (
                "transition_id", "anchor_id", "anchor_us", "preset_id", "render_mode", "state",
            )
        })
    if not transition_decisions:
        raise ValueError("transition motion decisions are empty")
    transition_contract = {
        "track_id": "transition_motion",
        "packaging_state": transition["state"],
        "native_verification_status": "not_verified_native",
        "catalog_id": transition.get("catalog_id"),
        "catalog_sha256": transition.get("catalog_sha256"),
        "decisions": transition_decisions,
    }
    if (
        transition_contract["catalog_id"] != "tiktok_transition_motion_v1"
        or not _sha256(transition_contract["catalog_sha256"])
    ):
        raise ValueError("invalid transition motion catalog binding")

    main_items = []
    for segment in tracks.get("video_001", {}).get("segments", []):
        source_id = segment.get("provenance", {}).get("source_id")
        source = sources.get(source_id)
        if (
            not isinstance(source, dict)
            or source.get("sha256") != segment.get("provenance", {}).get("source_fingerprint")
            or source.get("kind") not in {"video", "image"}
            or not isinstance(source.get("original_path"), str)
        ):
            raise ValueError("invalid main-video source binding")
        main_items.append(_formal_item(
            segment, source["original_path"], f"main_video:{segment['segment_id']}",
            photo=source["kind"] == "image",
        ))
    if not main_items:
        raise ValueError("main_video is empty")

    def audio_item(track_id: str, logical: str) -> dict:
        segments = tracks.get(track_id, {}).get("segments", [])
        fingerprint = segments[0].get("provenance", {}).get("source_fingerprint") if len(segments) == 1 else None
        matches = [value for value in assets.values() if value.get("sha256") == fingerprint]
        if len(matches) != 1:
            raise ValueError(f"invalid {logical} binding")
        asset = matches[0]
        asset_id = asset["asset_id"]
        return _formal_item(segments[0], asset.get("file"), f"{logical}:{asset_id}")

    voice = audio_item("voice_001", "voiceover")
    music = audio_item("music_001", "bgm")
    sfx_decisions = [
        item for item in packaging.get("sfx_packaging", {}).get("decisions", [])
        if packaging.get("selected_variant_id") == timeline.get("video_id")
        and item.get("variant_id") == timeline.get("video_id")
        and item.get("state") == "selected"
    ]
    sfx_items = []
    for decision in sfx_decisions:
        asset = assets.get(decision.get("asset_id"))
        if (
            not isinstance(asset, dict) or asset.get("kind") != "sfx"
            or asset.get("sha256") != decision.get("asset_sha256")
            or not isinstance(asset.get("file"), str)
            or not all(_finite(decision.get(key)) for key in ("at_us", "source_start_us", "duration_us", "gain_db"))
            or decision["at_us"] < 0 or decision["source_start_us"] < 0
            or decision["duration_us"] <= 0
            or decision["at_us"] + decision["duration_us"] > timeline["duration_us"]
        ):
            raise ValueError("invalid sfx event binding")
        sfx_items.append({
            "ref": f'sfx:{decision["decision_id"]}', "path": asset["file"],
            "start": decision["at_us"] / 1_000_000,
            "duration": decision["duration_us"] / 1_000_000,
            "sourceStart": decision["source_start_us"] / 1_000_000,
            "volume": 10 ** (decision["gain_db"] / 20),
        })
    sfx_state = "event_clips"
    if not sfx_items:
        placeholders = [value for value in assets.values() if value.get("kind") == "placeholder_silence"]
        if len(placeholders) != 1 or not isinstance(placeholders[0].get("file"), str) or not _sha256(placeholders[0].get("sha256")):
            raise ValueError("invalid sfx placeholder binding")
        sfx_asset = placeholders[0]
        sfx_items = [{
            "ref": f"sfx:{sfx_asset['asset_id']}", "path": sfx_asset["file"],
            "start": 0.0, "duration": timeline["duration_us"] / 1_000_000,
            "sourceStart": 0.0, "volume": 0.0,
        }]
        sfx_state = "placeholder_silence"

    groups = _preview_only_caption_groups(timings["segments"])
    caption_items = [{
        "ref": f"caption_motion:caption_{index:03d}",
        "text": group["text"],
        "start": group["start_us"] / 1_000_000,
        "duration": (group["end_us"] - group["start_us"]) / 1_000_000,
        "fontSize": 18, "color": "#FFFFFF", "x": 0.0, "y": -0.56,
    } for index, group in enumerate(groups, 1)]

    product_id = packaging.get("preset", {}).get("parameters", {}).get("product_source_id")
    product = sources.get(product_id)
    if not isinstance(product, dict) or product.get("kind") != "image" or not isinstance(product.get("original_path"), str):
        raise ValueError("invalid dynamic packaging product binding")
    product_segments = [timings["segments"][1] if len(timings["segments"]) > 1 else timings["segments"][0], timings["segments"][-1]]
    product_items = []
    for index, segment in enumerate({item["segment_id"]: item for item in product_segments}.values(), 1):
        product_items.append({
            "ref": f"dynamic_packaging:product_{index:03d}", "path": product["original_path"],
            "type": "photo", "start": segment["start_us"] / 1_000_000,
            "duration": (segment["end_us"] - segment["start_us"]) / 1_000_000,
            "sourceStart": 0.0, "volume": 0.0, "scale": 0.42, "rotation": 0.0, "x": 0.45, "y": -0.45,
        })
    cta = timings["segments"][-1]
    dynamic_text = {
        "ref": "dynamic_packaging:cta", "text": cta["text"],
        "start": cta["start_us"] / 1_000_000,
        "duration": (cta["end_us"] - cta["start_us"]) / 1_000_000,
        "fontSize": 18, "color": "#FFFFFF", "x": 0.0, "y": 0.35,
    }
    canvas = timeline.get("canvas", {})
    compile_tracks = [
        {"type": "video", "name": "main_video", "items": main_items},
        {"type": "text", "name": "caption_motion", "items": caption_items},
        {"type": "video", "name": "dynamic_packaging_visual", "items": product_items},
        {"type": "text", "name": "dynamic_packaging_text", "items": [dynamic_text]},
        {"type": "audio", "name": "voiceover", "items": [voice]},
        {"type": "audio", "name": "bgm", "items": [music]},
        {"type": "audio", "name": "sfx", "items": sfx_items},
    ]
    operations = []
    for item in caption_items:
        operations.extend((
            {"op": "keyframe", "target": item["ref"], "property": "alpha", "time": 0.0, "value": 0.0, "easing": "linear"},
            {"op": "keyframe", "target": item["ref"], "property": "alpha", "time": min(0.18, item["duration"] / 3), "value": 1.0, "easing": "ease-out"},
        ))
    for item in product_items:
        operations.extend((
            {"op": "keyframe", "target": item["ref"], "property": "uniform_scale", "time": 0.0, "value": 0.72, "easing": "linear"},
            {"op": "keyframe", "target": item["ref"], "property": "uniform_scale", "time": min(0.35, item["duration"] / 3), "value": 1.0, "easing": "ease-out"},
        ))
    operations.extend((
        {"op": "keyframe", "target": dynamic_text["ref"], "property": "alpha", "time": 0.0, "value": 0.0, "easing": "linear"},
        {"op": "keyframe", "target": dynamic_text["ref"], "property": "alpha", "time": 0.22, "value": 1.0, "easing": "ease-out"},
    ))
    logical = {
        "main_video": {"native_track_names": ["main_video"], "element_refs": [item["ref"] for item in main_items], "flattened": False},
        "caption_motion": {
            "native_track_names": ["caption_motion"],
            "element_refs": [item["ref"] for item in caption_items],
            "flattened": False, "timing_source": "preview_only_proportional",
        },
        "dynamic_packaging": {"native_track_names": ["dynamic_packaging_visual", "dynamic_packaging_text"], "element_refs": [item["ref"] for item in [*product_items, dynamic_text]], "flattened": False},
        "voiceover": {"native_track_names": ["voiceover"], "element_refs": [voice["ref"]], "flattened": False},
        "bgm": {"native_track_names": ["bgm"], "element_refs": [music["ref"]], "flattened": False},
        "sfx": {"native_track_names": ["sfx"], "element_refs": [item["ref"] for item in sfx_items], "flattened": False, "state": sfx_state},
    }
    return {
        "version": "1.0", "required_targets": ["capcut"], "logical_tracks": logical,
        "transition_motion": transition_contract,
        "optional_tracks": list(profile.get("optional_tracks", [])),
        "compile_spec": {
            "name": f"{profile.get('draft_name_prefix', 'tiktok')}_{timeline['video_id']}",
            "width": canvas.get("width"), "height": canvas.get("height"), "fps": timeline.get("fps", 30),
            "ratio": "9:16", "tracks": compile_tracks, "operations": operations,
        },
    }
