"""Deterministic, constrained HyperFrames preview generation."""

import copy
import html
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from .io import atomic_write_json, atomic_write_text
from .framework import legacy_word_timings_allowed, schema_matches
from .caption_motion import (
    CATALOG_PATH, build_caption_groups, load_caption_catalog,
    load_formal_words, render_caption_layer,
)
from .packaging import (
    DYNAMIC_PACKAGING_CATALOG_PATH,
    build_structured_dynamic_packaging,
    load_dynamic_packaging_observations,
    packaging_plan_sha256,
    roughcut_timeline_path,
    sha256_file,
)
from .packaging_contract import validate_packaged_timeline
from .transition_motion import (
    TRANSITION_CATALOG_PATH, build_structured_transition_motion, load_transition_catalog,
    load_transition_observations, plan_transition_motion,
)
from .sfx_packaging import plan_sfx_packaging


_CAPABILITIES = {
    "text.basic": "preview_supported_approx",
    "caption.basic_style": "preview_supported_approx",
    "sticker.image": "preview_supported_approx",
    "keyframe.transform": "preview_supported",
    "speed.constant": "unknown",
    "transition.crossfade": "preview_supported_approx",
    "effect.video_preset": "unknown",
    "audio.fade": "unknown",
}
_SUPPORTED = {"preview_supported", "preview_supported_approx"}
_STYLE_KEYS = {"version", "style_id", "colors", "font_family", "safe_area"}
_SAFE_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_SAFE_FONT = re.compile(r"[A-Za-z][A-Za-z0-9 -]{0,63}")
_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_OWNED_ASSET_NAME = re.compile(
    r"([0-9a-f]{64})\.(?:png|jpg|jpeg|mp4|mov|webm|m4v|wav|mp3|m4a|aac|flac|ogg)"
)
_ROUGH_CUT_KEYS = {
    "segment_id", "source_range", "timeline_range", "volume", "transform", "provenance",
}
_ENRICHED_V1_KEYS = _ROUGH_CUT_KEYS | {
    "asset_kind", "text", "opacity", "speed", "style_preset", "keyframes",
}
_V1_TRACKS = {
    ("video_001", "video"): "video",
    ("voice_001", "voice"): "audio",
    ("music_001", "music"): "audio",
}
_MEDIA_SUFFIXES = {
    "video": {".mp4", ".mov", ".webm", ".m4v"},
    "audio": {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg"},
}
_STYLE_PRESETS = {
    ("text", "cta.primary"): "text text-cta",
    ("text", "title.primary"): "text text-title",
    ("text", "text.basic"): "text",
    ("caption", "caption.basic"): "text caption",
    ("caption", "caption.primary"): "text caption",
    ("caption", "cta.primary"): "text caption",
}
_EASING = {"keyframe": "none", "crossfade": "none"}
_FORMAL_PRESETS = {("tiktok_shop_warm_product", 1)}
_FORMAL_LEGACY_LAYERS = ["caption_motion", "dynamic_packaging"]
_FORMAL_LAYERS = [*_FORMAL_LEGACY_LAYERS, "transition_motion"]
_FORMAL_LAYER_SETS = (
    ("caption_motion",), tuple(_FORMAL_LEGACY_LAYERS), tuple(_FORMAL_LAYERS),
)
_FORMAL_HYPERFRAMES_VERSION = "0.7.86"
_STICKER_CATALOG_PATH = (
    Path(__file__).parents[1]
    / "skills/tiktok-smart-remixer/assets/sticker-presets/catalog.json"
)
_TRANSITION_RENDER_MODES = {
    "opening.focus_reveal": "opening_reveal",
    "cut.hard": "hard_cut",
    "cut.flash_white": "single_cut_overlay",
    "cut.dip_black": "single_cut_overlay",
    "cut.radial_burst": "single_cut_overlay",
    "cut.brush_wipe": "single_cut_overlay",
    "cut.directional_whip": "dual_shot_blend",
    "cut.soft_dissolve": "dual_shot_blend",
    "cut.spin": "dual_shot_blend",
    "cut.diagonal_wipe": "dual_shot_blend",
    "cut.radial_zoom": "dual_shot_blend",
}


class HyperFramesVerificationError(ValueError):
    def __init__(self, message: str, report: dict):
        super().__init__(message)
        self.hyperframes_failure = {
            "status": "failed",
            "failed_phase": report.get("failed_phase"),
            "commands": report.get("commands", []),
        }


def hyperframes_runtime_identity(requested_path: object) -> dict:
    if not isinstance(requested_path, str) or not requested_path or not Path(requested_path).is_absolute():
        raise ValueError("formal HyperFrames runtime must be absolute")
    requested = Path(requested_path)
    try:
        resolved = requested.resolve(strict=True)
    except OSError as error:
        raise ValueError("formal HyperFrames runtime is unavailable") from error
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise ValueError("formal HyperFrames runtime is unavailable")
    try:
        result = subprocess.run(
            [str(resolved), "--version"], cwd=resolved.parent,
            timeout=30, capture_output=True, text=True, check=False, shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError("formal HyperFrames runtime version probe failed") from error
    output = "\n".join(value for value in (result.stdout, result.stderr) if isinstance(value, str))
    versions = re.findall(r"(?<![0-9.])(\d+\.\d+\.\d+)(?![0-9.])", output)
    if result.returncode != 0 or versions != [_FORMAL_HYPERFRAMES_VERSION]:
        raise ValueError("formal HyperFrames runtime version mismatch")
    return {
        "requested_path": str(requested),
        "resolved_path": str(resolved),
        "sha256": sha256_file(resolved),
        "version": versions[0],
    }


def hyperframes_capabilities() -> dict[str, str]:
    return dict(_CAPABILITIES)


def _atomic_copy(source: Path, destination: Path) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        shutil.copyfile(source, temporary)
        temporary.replace(destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _load_object(path: Path, label: str) -> dict:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid {label}: {path}") from error
    if not isinstance(payload, dict):
        raise ValueError(f"invalid {label}: {path}")
    return payload


def _valid_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _validate_style(style: dict) -> None:
    if set(style) != _STYLE_KEYS or style["version"] != "1.0":
        raise ValueError("invalid visual style")
    if not isinstance(style["style_id"], str) or _SAFE_TOKEN.fullmatch(style["style_id"]) is None:
        raise ValueError("invalid visual style id")
    if not isinstance(style["font_family"], str) or _SAFE_FONT.fullmatch(style["font_family"]) is None:
        raise ValueError("invalid visual style font")
    colors = style["colors"]
    if not isinstance(colors, dict) or not colors or not all(
        isinstance(name, str)
        and _SAFE_TOKEN.fullmatch(name) is not None
        and isinstance(color, str)
        and _COLOR.fullmatch(color)
        for name, color in colors.items()
    ):
        raise ValueError("invalid visual style colors")
    safe_area = style["safe_area"]
    if not isinstance(safe_area, dict) or set(safe_area) != {"top", "right", "bottom", "left"} or not all(
        isinstance(value, int) and not isinstance(value, bool) and value >= 0
        for value in safe_area.values()
    ):
        raise ValueError("invalid visual style safe area")


def _seconds(value_us: int) -> str:
    return f"{value_us / 1_000_000:.6f}".rstrip("0").rstrip(".") or "0"


def _js_number(value) -> str:
    if not _valid_number(value):
        raise ValueError("invalid preview numeric value")
    if float(value).is_integer():
        return str(int(value))
    return json.dumps(value, allow_nan=False, separators=(",", ":"))


def _is_v1_segment(segment: dict) -> bool:
    return (
        set(segment) == _ROUGH_CUT_KEYS
        or (
            set(segment) == _ENRICHED_V1_KEYS
            and segment["asset_kind"] in {"video", "audio"}
        )
    )


def _v1_origins(packaged_path: Path, packaged: dict) -> dict[tuple[str, str, str], dict]:
    if not any(
        _is_v1_segment(segment) and set(segment) == _ENRICHED_V1_KEYS
        for track in packaged["tracks"]
        for segment in track["segments"]
    ):
        return {}
    try:
        roughcut_path = roughcut_timeline_path(packaged_path.parent)
    except ValueError as error:
        raise ValueError("enriched V1 media requires its exact parent roughcut") from error
    if sha256_file(roughcut_path) != packaged["parent_timeline_sha256"]:
        raise ValueError("enriched V1 media requires its exact parent roughcut")
    roughcut = _load_object(roughcut_path, "parent roughcut timeline")
    if not isinstance(roughcut.get("tracks"), list):
        raise ValueError("invalid parent roughcut timeline")
    origins = {}
    for track in roughcut["tracks"]:
        if not isinstance(track, dict) or not isinstance(track.get("segments"), list):
            raise ValueError("invalid parent roughcut timeline")
        for segment in track["segments"]:
            if not isinstance(segment, dict):
                raise ValueError("invalid parent roughcut timeline")
            key = (track.get("track_id"), track.get("type"), segment.get("segment_id"))
            if key in origins:
                raise ValueError("duplicate parent V1 media identity")
            origins[key] = segment
    return origins


def _segment_capabilities(segment: dict) -> tuple[bool, bool, bool]:
    duration_us = segment["timeline_range"]["end_us"] - segment["timeline_range"]["start_us"]
    frames = segment["keyframes"]
    if any(frame["offset_us"] > duration_us for frame in frames):
        raise ValueError("keyframe offset exceeds segment duration")
    return (
        segment["speed"] != 1,
        any(frame["property"] == "volume" for frame in frames),
        any(frame["property"] != "volume" for frame in frames),
    )


def _actual_capabilities(
    packaged: dict,
    origins: dict[tuple[str, str, str], dict],
) -> tuple[set[str], set[str]]:
    actual = set()
    allowed_unsupported = set()
    packaging_unsupported = set()
    track_ids = [track["track_id"] for track in packaged["tracks"]]
    if len(track_ids) != len(set(track_ids)):
        raise ValueError("duplicate track_id")
    for track in packaged["tracks"]:
        for segment in track["segments"]:
            if _is_v1_segment(segment):
                if track["track_id"].startswith("packaging:"):
                    raise ValueError("packaging media cannot use a V1 segment shape")
                expected_kind = _V1_TRACKS.get((track["track_id"], track["type"]))
                if expected_kind is None:
                    raise ValueError("invalid V1 media track identity")
                provenance = segment.get("provenance")
                if (
                    not isinstance(provenance, dict)
                    or set(provenance) != {"source_id", "source_fingerprint"}
                    or not all(isinstance(value, str) and value for value in provenance.values())
                ):
                    raise ValueError("invalid closed V1 media segment")
                if set(segment) == _ENRICHED_V1_KEYS:
                    if (
                        segment["asset_kind"] != expected_kind
                        or segment["text"] != ""
                        or segment["opacity"] != 1
                        or segment["style_preset"] != "source.default"
                    ):
                        raise ValueError("invalid planner-enriched V1 media segment")
                    original = origins.get((
                        track["track_id"],
                        track["type"],
                        segment["segment_id"],
                    ))
                    if (
                        not isinstance(original, dict)
                        or set(original) != _ROUGH_CUT_KEYS
                        or any(
                            segment[key] != original[key]
                            for key in (
                                "timeline_range",
                                "volume",
                                "transform",
                                "provenance",
                            )
                        )
                    ):
                        raise ValueError("planner-enriched V1 media lost producer provenance")
                    expected_source = original["source_range"]
                    if segment["speed"] != 1:
                        duration_us = (
                            segment["timeline_range"]["end_us"]
                            - segment["timeline_range"]["start_us"]
                        )
                        expected_source = {
                            "start_us": original["source_range"]["start_us"],
                            "end_us": (
                                original["source_range"]["start_us"]
                                + round(duration_us * segment["speed"])
                            ),
                        }
                    if segment["source_range"] != expected_source:
                        raise ValueError("planner-enriched V1 media lost source provenance")
                    speed, volume_frames, visual_frames = _segment_capabilities(segment)
                    if speed:
                        if track["type"] != "video":
                            raise ValueError("invalid planner-enriched V1 speed")
                        actual.add("speed.constant")
                        allowed_unsupported.add("speed.constant")
                    if volume_frames:
                        if track["type"] != "music":
                            raise ValueError("invalid planner-enriched V1 audio fade")
                        actual.add("audio.fade")
                        allowed_unsupported.add("audio.fade")
                    if visual_frames:
                        if track["type"] != "video":
                            raise ValueError("invalid planner-enriched V1 keyframes")
                        actual.add("keyframe.transform")
                continue
            kind = segment["asset_kind"]
            if kind in {"video", "audio"}:
                raise ValueError("packaging media cannot bypass portable capabilities")
            if kind == "text":
                capability = {
                    "text": "text.basic",
                    "caption": "caption.basic_style",
                }.get(track["type"])
                if capability is None:
                    raise ValueError("packaging text requires a text or caption track")
                if (track["type"], segment["style_preset"]) not in _STYLE_PRESETS:
                    raise ValueError(f"unsupported HyperFrames style preset: {segment['style_preset']}")
                actual.add(capability)
            elif kind == "image":
                if track["type"] != "overlay":
                    raise ValueError("packaging image requires an overlay track")
                actual.add("sticker.image")
            else:
                raise ValueError("unsupported packaging asset kind")
            speed, volume_frames, visual_frames = _segment_capabilities(segment)
            if speed:
                actual.add("speed.constant")
                packaging_unsupported.add("speed.constant")
            if volume_frames:
                actual.add("audio.fade")
                packaging_unsupported.add("audio.fade")
            if visual_frames:
                actual.add("keyframe.transform")
    if packaged["transitions"]:
        actual.add("transition.crossfade")
    if packaged["effects"]:
        actual.add("effect.video_preset")
    return actual, allowed_unsupported - packaging_unsupported


def _validate_capabilities(
    packaged: dict,
    origins: dict[tuple[str, str, str], dict],
) -> list[str]:
    actual, allowed_unsupported = _actual_capabilities(packaged, origins)
    declared = set(packaged["required_capabilities"])
    if actual != declared:
        missing = sorted(actual - declared)
        unused = sorted(declared - actual)
        raise ValueError(f"capability declaration mismatch: missing={missing}, unused={unused}")
    unsupported = sorted(operation for operation in declared if _CAPABILITIES[operation] not in _SUPPORTED)
    blocked = sorted(set(unsupported) - allowed_unsupported)
    if blocked:
        raise ValueError(f"HyperFrames preview unsupported: {blocked}")
    operation_ids = [item["operation_id"] for item in packaged["transitions"]]
    ranges = [(item["start_us"], item["end_us"]) for item in packaged["transitions"]]
    if len(operation_ids) != len(set(operation_ids)) or len(ranges) != len(set(ranges)):
        raise ValueError("duplicate crossfade operation id or range")
    for transition in packaged["transitions"]:
        if transition["preset"] != "crossfade":
            raise ValueError("HyperFrames preview supports only crossfade transitions")
    return unsupported


def _safe_job_file(job_root: Path, value, label: str) -> Path:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError(f"invalid {label} asset path")
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"invalid {label} asset path")
    candidate = job_root / relative
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(job_root)
    except (OSError, ValueError) as error:
        raise ValueError(f"{label} asset must be a job-contained file") from error
    if not resolved.is_file():
        raise ValueError(f"{label} asset must be a job-contained file")
    return resolved


def _v1_media_file(job_root: Path, source_id, kind: str) -> Path:
    try:
        source = _safe_job_file(job_root, source_id, kind)
    except ValueError as direct_error:
        try:
            materials = _load_object(job_root / "materials" / "materials.json", "materials")
        except ValueError:
            raise direct_error
        clip = next(
            (
                item for item in materials.get("clips", [])
                if isinstance(item, dict) and item.get("clip_id") == source_id
            ),
            None,
        )
        if not isinstance(clip, dict):
            raise direct_error
        source = _safe_job_file(job_root, clip.get("file"), kind)
    if source.suffix.lower() not in _MEDIA_SUFFIXES[kind]:
        raise ValueError(f"unsupported V1 {kind} asset")
    return source


def _image_file(job_root: Path, value) -> Path:
    source = _safe_job_file(job_root, value, "image")
    suffix = source.suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg"}:
        raise ValueError("HyperFrames image must be PNG or JPG")
    prefix = source.read_bytes()[:8]
    if suffix == ".png" and prefix != b"\x89PNG\r\n\x1a\n":
        raise ValueError("invalid PNG image")
    if suffix in {".jpg", ".jpeg"} and not prefix.startswith(b"\xff\xd8\xff"):
        raise ValueError("invalid JPG image")
    return source


def _collect_assets(
    packaged: dict,
    job_root: Path,
) -> tuple[dict[tuple[int, int], str], dict[str, Path], str]:
    urls = {}
    copies = {}
    legacy_fingerprint = False
    for track_index, track in enumerate(packaged["tracks"]):
        for segment_index, segment in enumerate(track["segments"]):
            if _is_v1_segment(segment):
                kind = "video" if track["type"] == "video" else "audio"
                source = _v1_media_file(job_root, segment["provenance"]["source_id"], kind)
            elif segment["asset_kind"] == "image":
                source = _image_file(job_root, segment["asset_path"])
            else:
                continue
            digest = sha256_file(source)
            fingerprint = segment["provenance"]["source_fingerprint"]
            if _SHA256.fullmatch(fingerprint):
                if fingerprint != digest:
                    raise ValueError("source fingerprint does not match source bytes")
            else:
                legacy_fingerprint = True
            name = f"{digest}{source.suffix.lower()}"
            urls[(track_index, segment_index)] = f"assets/{name}"
            copies[name] = source
    status = (
        "unverifiable_legacy"
        if legacy_fingerprint
        else "verified"
        if copies
        else "not_applicable"
    )
    return urls, copies, status


def _keyframe_calls(selector: str, segment: dict) -> list[str]:
    grouped = {}
    for frame in segment.get("keyframes", []):
        if frame["property"] == "volume":
            raise ValueError("HyperFrames preview unsupported: audio.fade")
        grouped.setdefault(frame["offset_us"], {})[frame["property"]] = frame["value"]
    calls = []
    start_us = segment["timeline_range"]["start_us"]
    previous_offset = 0
    for offset_us, values in sorted(grouped.items()):
        scale_x, scale_y = values.get("scale_x"), values.get("scale_y")
        if (scale_x is None) != (scale_y is None) or (scale_x is not None and scale_x != scale_y):
            raise ValueError("HyperFrames preview requires uniform scale keyframes")
        properties = {
            "x": values.get("x"),
            "y": values.get("y"),
            "scale": scale_x,
            "rotation": values.get("rotation_deg"),
            "opacity": values.get("opacity"),
        }
        visual = {name: value for name, value in properties.items() if value is not None}
        if not visual:
            continue
        arguments = ", ".join(f"{name}: {_js_number(value)}" for name, value in visual.items())
        if offset_us == 0:
            calls.append(f"tl.set({selector}, {{ {arguments} }}, {_seconds(start_us)});")
        else:
            duration = _seconds(offset_us - previous_offset)
            position = _seconds(start_us + previous_offset)
            calls.append(
                f"tl.to({selector}, {{ {arguments}, duration: {duration}, "
                f"ease: {json.dumps(_EASING['keyframe'])} }}, {position});"
            )
        previous_offset = offset_us
    return calls


def _segment_calls(element_id: str, segment: dict, visual: bool) -> list[str]:
    if not visual:
        return []
    transform = segment["transform"]
    if transform["scale_x"] != transform["scale_y"]:
        raise ValueError("HyperFrames preview requires uniform scale")
    selector = json.dumps(f"#{element_id}")
    opacity = segment.get("opacity", 1)
    properties = {
        "x": transform["x"],
        "y": transform["y"],
        "scale": transform["scale_x"],
        "rotation": transform["rotation_deg"],
        "opacity": opacity,
    }
    arguments = ", ".join(f"{name}: {_js_number(value)}" for name, value in properties.items())
    start = _seconds(segment["timeline_range"]["start_us"])
    end = _seconds(segment["timeline_range"]["end_us"])
    return [
        f"tl.set({selector}, {{ opacity: 0 }}, 0);",
        f"tl.set({selector}, {{ {arguments} }}, {start});",
        *_keyframe_calls(selector, segment),
        f"tl.set({selector}, {{ opacity: 0 }}, {end});",
    ]


def _segment_html(
    element_id: str,
    track_index: int,
    track: dict,
    segment: dict,
    asset_url: Optional[str],
) -> tuple[str, bool]:
    start = _seconds(segment["timeline_range"]["start_us"])
    duration = _seconds(segment["timeline_range"]["end_us"] - segment["timeline_range"]["start_us"])
    attrs = (
        f'id="{element_id}" data-start="{start}" data-duration="{duration}" '
        f'data-track-index="{track_index}"'
    )
    if _is_v1_segment(segment):
        media_start = _seconds(segment["source_range"]["start_us"])
        source = html.escape(asset_url or "", quote=True)
        if track["type"] == "video":
            return (
                f'<video {attrs} data-media-start="{media_start}" src="{source}" muted playsinline></video>',
                True,
            )
        return (
            f'<audio {attrs} data-media-start="{media_start}" src="{source}" '
            f'data-volume="{_js_number(segment["volume"])}"></audio>',
            False,
        )
    if segment["asset_kind"] == "text":
        css_class = _STYLE_PRESETS[(track["type"], segment["style_preset"])]
        return (
            f'<div {attrs} class="{css_class}">{html.escape(segment["text"], quote=True)}</div>',
            True,
        )
    if segment["asset_kind"] == "image":
        source = html.escape(asset_url or "", quote=True)
        return f'<img {attrs} src="{source}" alt="">', True
    raise ValueError("packaging media cannot bypass portable capabilities")


def _transition_calls(transitions: list[dict], visuals: list[dict]) -> list[str]:
    calls = []
    used_boundaries = set()
    for transition in transitions:
        start_us, end_us = transition["start_us"], transition["end_us"]
        sources = [
            item for item in visuals
            if item["start_us"] < start_us and item["end_us"] == end_us
        ]
        targets = [
            item for item in visuals
            if item["start_us"] == start_us and item["end_us"] > end_us
        ]
        if len(sources) != 1 or len(targets) != 1 or sources[0]["id"] == targets[0]["id"]:
            raise ValueError("crossfade source and target cannot be determined uniquely")
        source, target = sources[0], targets[0]
        if source["track_index"] == target["track_index"]:
            raise ValueError("crossfade source and target must use different tracks")
        boundaries = {
            (source["id"], "end", end_us),
            (target["id"], "start", start_us),
        }
        if used_boundaries & boundaries:
            raise ValueError("crossfade conflicts on a visual boundary")
        used_boundaries.update(boundaries)
        source_selector = json.dumps(f"#{source['id']}")
        target_selector = json.dumps(f"#{target['id']}")
        start = _seconds(start_us)
        duration = _seconds(end_us - start_us)
        calls.extend([
            f"tl.set({target_selector}, {{ opacity: 0 }}, {start});",
            f"tl.to({source_selector}, {{ opacity: 0, duration: {duration}, "
            f"ease: {json.dumps(_EASING['crossfade'])} }}, {start});",
            f"tl.to({target_selector}, {{ opacity: {_js_number(target['opacity'])}, duration: {duration}, "
            f"ease: {json.dumps(_EASING['crossfade'])} }}, {start});",
        ])
    return calls


def _markdown(value: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()#+.!|>\-])", r"\\\1", value)


def _design(style: dict) -> str:
    colors = "\n".join(
        f"- {_markdown(name)}: {_markdown(color)}"
        for name, color in sorted(style["colors"].items())
    )
    return (
        "# DESIGN\n\n"
        f"## Style ID\n\n{_markdown(style['style_id'])}\n\n"
        f"## Colors\n\n{colors}\n\n"
        f"## Typography\n\n{_markdown(style['font_family'])}\n\n"
        "## Motion\n\nOnly deterministic x/y/uniform-scale/rotation/opacity transforms.\n\n"
        "## What NOT to Do\n\nNo raw HTML, CSS, JavaScript, easing, selectors, shaders, or undeclared transitions.\n"
    )


def _project_html(packaged: dict, style: dict, asset_urls: dict[tuple[int, int], str]) -> str:
    canvas = packaged.get("canvas", {"width": 1080, "height": 1920})
    width, height = canvas["width"], canvas["height"]
    if (
        not isinstance(width, int)
        or isinstance(width, bool)
        or width <= 0
        or not isinstance(height, int)
        or isinstance(height, bool)
        or height <= 0
    ):
        raise ValueError("invalid preview canvas")
    duration_us = max(
        [packaged.get("duration_us", 0)]
        + [
            segment["timeline_range"]["end_us"]
            for track in packaged["tracks"]
            for segment in track["segments"]
        ]
    )
    if not isinstance(duration_us, int) or isinstance(duration_us, bool) or duration_us <= 0:
        raise ValueError("invalid preview duration")
    background = style["colors"].get("background", next(iter(sorted(style["colors"].values()))))
    text_color = style["colors"].get("text", style["colors"].get("primary", background))
    safe = style["safe_area"]
    elements, calls, visuals = [], [], []
    for track_index, track in enumerate(packaged["tracks"]):
        for segment_index, segment in enumerate(track["segments"]):
            element_id = f"el_{track_index + 1:03d}_{segment_index + 1:03d}"
            markup, visual = _segment_html(
                element_id,
                track_index,
                track,
                segment,
                asset_urls.get((track_index, segment_index)),
            )
            elements.append(markup)
            calls.extend(_segment_calls(element_id, segment, visual))
            if visual:
                visuals.append({
                    "id": element_id,
                    "track_index": track_index,
                    "start_us": segment["timeline_range"]["start_us"],
                    "end_us": segment["timeline_range"]["end_us"],
                    "opacity": segment.get("opacity", 1),
                })
    calls.extend(_transition_calls(packaged["transitions"], visuals))
    css = (
        f'body {{ margin: 0; background: {background}; color: {text_color}; '
        f'font-family: {json.dumps(style["font_family"])}; }}\n'
        f"#preview {{ width: {width}px; height: {height}px; overflow: hidden; box-sizing: border-box; "
        f"padding: {safe['top']}px {safe['right']}px {safe['bottom']}px {safe['left']}px; "
        f"background: {background}; }}\n"
        ".text { box-sizing: border-box; max-width: 100%; font-size: 60px; line-height: 1.1; }\n"
        ".text-title { font-size: 88px; font-weight: 900; }\n"
        ".caption { font-size: 44px; font-weight: 700; }\n"
        "img, video { max-width: 100%; max-height: 100%; }\n"
    )
    lines = "\n      ".join(calls)
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>HyperFrames Preview</title><style>
{css}</style></head>
<body>
  <div id="preview" data-composition-id="preview" data-start="0" data-duration="{_seconds(duration_us)}" data-width="{width}" data-height="{height}">
    {' '.join(elements)}
  </div>
  <script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>
  <script>
    window.__timelines = window.__timelines || {{}};
    const tl = gsap.timeline({{ paused: true }});
      {lines}
    window.__timelines["preview"] = tl;
  </script>
</body>
</html>
"""


def _within(path: Path, directory: Path) -> bool:
    try:
        path.relative_to(directory)
        return True
    except ValueError:
        return False


def _preflight_output(
    packaged_path: Path,
    style_path: Path,
    output_dir: Path,
    copies: dict[str, Path],
) -> None:
    if output_dir.is_symlink() or (output_dir.exists() and not output_dir.is_dir()):
        raise ValueError("invalid HyperFrames output directory")
    output_root = output_dir.resolve()
    assets_dir = output_root / "assets"
    if assets_dir.is_symlink() or (assets_dir.exists() and not assets_dir.is_dir()):
        raise ValueError("invalid HyperFrames assets directory")
    sources = {source.resolve(strict=True) for source in copies.values()}
    inputs = {
        packaged_path.resolve(strict=True),
        style_path.resolve(strict=True),
        *sources,
    }
    if any(_within(source, assets_dir) for source in inputs):
        raise ValueError("output assets directory contains an input source")
    targets = {
        output_root / "index.html": output_root,
        output_root / "DESIGN.md": output_root,
        output_root / "verification.json": output_root,
        **{
            assets_dir / name: assets_dir
            for name in copies
        },
    }
    for target, expected_parent in targets.items():
        if target.is_symlink():
            raise ValueError("HyperFrames output target collision")
        resolved = target.resolve()
        if resolved.parent != expected_parent or resolved in inputs:
            raise ValueError("HyperFrames output target collides with an input")


def _old_owned_assets(output_dir: Path) -> set[str]:
    report_path = output_dir / "verification.json"
    if report_path.is_symlink() or not report_path.is_file():
        return set()
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        artifacts = report.get("artifacts")
        index_path = output_dir / "index.html"
        design_path = output_dir / "DESIGN.md"
        if (
            not isinstance(artifacts, dict)
            or index_path.is_symlink()
            or design_path.is_symlink()
            or artifacts.get("index_html_sha256") != sha256_file(index_path)
            or artifacts.get("design_sha256") != sha256_file(design_path)
        ):
            return set()
        index = index_path.read_text(encoding="utf-8")
        assets = report.get("asset_sha256")
    except (OSError, json.JSONDecodeError, AttributeError):
        return set()
    if not isinstance(assets, dict):
        return set()
    assets_dir = output_dir / "assets"
    owned = set()
    for name, digest in assets.items():
        match = _OWNED_ASSET_NAME.fullmatch(name) if isinstance(name, str) else None
        if match is None or not isinstance(digest, str) or digest != match.group(1):
            continue
        if f'src="assets/{name}"' not in index:
            continue
        target = assets_dir / name
        if target.is_symlink():
            owned.add(name)
        elif target.is_file():
            try:
                if sha256_file(target) == digest:
                    owned.add(name)
            except OSError:
                pass
    return owned


def _replace_assets(
    output_dir: Path,
    copies: dict[str, Path],
    old_owned: set[str],
) -> dict[str, str]:
    assets_dir = output_dir / "assets"
    for name in sorted(old_owned - set(copies)):
        target = assets_dir / name
        if target.is_symlink() or target.is_file():
            target.unlink()
    hashes = {}
    if copies:
        assets_dir.mkdir(exist_ok=True)
        for name, source in sorted(copies.items()):
            destination = assets_dir / name
            if destination.is_symlink() or (destination.exists() and not destination.is_file()):
                raise ValueError("invalid HyperFrames asset target")
            _atomic_copy(source, destination)
            hashes[name] = sha256_file(destination)
    return hashes


def _build_legacy_hyperframes_project(packaged_path: Path, style_path: Path, output_dir: Path) -> dict:
    packaged_path, style_path, output_dir = Path(packaged_path), Path(style_path), Path(output_dir)
    packaged = _load_object(packaged_path, "packaged timeline")
    style = _load_object(style_path, "visual style")
    validate_packaged_timeline(packaged)
    _validate_style(style)
    unsupported = _validate_capabilities(
        packaged,
        _v1_origins(packaged_path, packaged),
    )
    job_root = style_path.parent.parent.resolve()
    asset_urls, copies, fingerprint_status = _collect_assets(packaged, job_root)
    project = _project_html(packaged, style, asset_urls)
    _preflight_output(packaged_path, style_path, output_dir, copies)
    old_owned = _old_owned_assets(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    asset_hashes = _replace_assets(output_dir, copies, old_owned)
    index_path, design_path = output_dir / "index.html", output_dir / "DESIGN.md"
    atomic_write_text(index_path, project)
    atomic_write_text(design_path, _design(style))
    report = {
        "status": "generated",
        "timeline_sha256": sha256_file(packaged_path),
        "style_sha256": sha256_file(style_path),
        "artifacts": {
            "index_html_sha256": sha256_file(index_path),
            "design_sha256": sha256_file(design_path),
        },
        "asset_sha256": asset_hashes,
        "fingerprint_status": fingerprint_status,
        "capabilities": {
            operation: _CAPABILITIES[operation]
            for operation in packaged["required_capabilities"]
        },
        "unsupported": unsupported,
    }
    atomic_write_json(output_dir / "verification.json", report)
    return report


def _formal_style(style: dict) -> dict:
    if set(style) != {"version", "preset_id", "revision", "parameters"} or style["version"] != "2.0":
        raise ValueError("invalid formal visual style")
    if (
        not isinstance(style["preset_id"], str)
        or _SAFE_TOKEN.fullmatch(style["preset_id"]) is None
        or not isinstance(style["revision"], int)
        or isinstance(style["revision"], bool)
        or style["revision"] < 1
    ):
        raise ValueError("invalid formal visual style")
    parameters = style["parameters"]
    if not isinstance(parameters, dict) or set(parameters) != {"colors", "font_family", "safe_area"}:
        raise ValueError("invalid formal visual style parameters")
    legacy = {"version": "1.0", "style_id": style["preset_id"], **parameters}
    _validate_style(legacy)
    required_colors = {"background", "primary", "accent", "caption_fill", "caption_outline", "text"}
    if set(legacy["colors"]) != required_colors:
        raise ValueError("invalid formal visual style colors")
    return legacy


def _formal_preset(packaging: dict, layers: tuple[str, ...]) -> dict:
    required_layers = [
        *_FORMAL_LEGACY_LAYERS,
        *(["transition_motion"] if "transition_motion" in layers else []),
    ]
    for layer in required_layers:
        value = packaging.get(layer)
        if (
            not isinstance(value, dict)
            or value.get("track_id") != layer
            or value.get("state") not in {"pending_verification", "portable_verified"}
        ):
            raise ValueError("invalid formal packaging layer")
    if packaging["dynamic_packaging"].get("mode") != "structured_v1":
        raise ValueError("structured dynamic packaging is required for formal rendering")
    if (
        "transition_motion" in layers
        and packaging["transition_motion"].get("mode") != "structured_v1"
    ):
        raise ValueError("structured transition motion is required for formal rendering")
    preset = packaging.get("preset")
    if not isinstance(preset, dict) or set(preset) != {"preset_id", "revision", "parameters"}:
        raise ValueError("invalid formal packaging preset")
    identity = (preset["preset_id"], preset["revision"])
    if identity not in _FORMAL_PRESETS:
        raise ValueError("unknown formal packaging preset")
    parameters = preset["parameters"]
    if not isinstance(parameters, dict) or set(parameters) != {"product_source_id"}:
        raise ValueError("invalid formal preset parameters")
    if not isinstance(parameters["product_source_id"], str) or _SAFE_TOKEN.fullmatch(parameters["product_source_id"]) is None:
        raise ValueError("invalid formal preset parameters")
    return preset


def _formal_job_canvas_fps(job: dict) -> tuple[dict, int]:
    canvas = job.get("canvas") if isinstance(job, dict) else None
    fps = job.get("fps") if isinstance(job, dict) else None
    if (
        not isinstance(canvas, dict) or set(canvas) != {"width", "height"}
        or not all(
            isinstance(canvas[key], int) and not isinstance(canvas[key], bool)
            and canvas[key] > 0 for key in canvas
        )
        or not isinstance(fps, (int, float)) or isinstance(fps, bool)
        or not math.isfinite(fps) or fps <= 0
    ):
        raise ValueError("invalid formal Job canvas or fps")
    return dict(canvas), round(fps)


def _formal_timeline(
    timeline: dict, job_canvas: dict, job_fps: int,
) -> tuple[int, int, int, int]:
    canvas = timeline.get("canvas")
    fps_value = timeline.get("fps", job_fps)
    if (
        not isinstance(canvas, dict)
        or set(canvas) != {"width", "height"}
        or not all(isinstance(canvas[key], int) and not isinstance(canvas[key], bool) and canvas[key] > 0 for key in canvas)
        or not isinstance(fps_value, (int, float))
        or isinstance(fps_value, bool)
        or not math.isfinite(fps_value)
        or fps_value <= 0
        or not isinstance(timeline.get("duration_us"), int)
        or isinstance(timeline.get("duration_us"), bool)
        or timeline["duration_us"] <= 0
        or canvas != job_canvas
        or fps_value != job_fps
    ):
        raise ValueError("formal timeline does not match current Job canvas or fps")
    return job_canvas["width"], job_canvas["height"], timeline["duration_us"], job_fps


def _formal_timings(timings: dict, duration_us: int) -> list[dict]:
    if timings.get("version") != "2.0" or timings.get("duration_us") != duration_us:
        raise ValueError("formal timings do not match timeline")
    segments = timings.get("segments")
    if not isinstance(segments, list) or not segments:
        raise ValueError("invalid formal timings")
    end = 0
    for segment in segments:
        if (
            not isinstance(segment, dict)
            or not isinstance(segment.get("segment_id"), str)
            or not isinstance(segment.get("text"), str)
            or not segment["text"]
            or segment.get("start_us") != end
            or not isinstance(segment.get("end_us"), int)
            or segment["end_us"] <= end
            or segment.get("duration_us") != segment["end_us"] - end
        ):
            raise ValueError("invalid formal timings")
        end = segment["end_us"]
    if end != duration_us:
        raise ValueError("formal timings do not cover timeline")
    return segments


def _manifest_asset(item: dict, root: Path, label: str) -> Path:
    value = item.get("file")
    path = Path(value) if isinstance(value, str) else Path()
    if not path.is_absolute():
        path = root / path
    try:
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise ValueError(f"missing formal {label} asset") from error
    if (
        not resolved.is_file()
        or resolved.stat().st_size != item.get("size_bytes")
        or sha256_file(resolved) != item.get("sha256")
    ):
        raise ValueError(f"formal {label} asset integrity mismatch")
    return resolved


def _formal_assets(
    asset_manifest: dict,
    source_manifest: dict,
    product_source_id: str,
    job_root: Path,
) -> tuple[Path, Path]:
    captions = [item for item in asset_manifest.get("assets", []) if isinstance(item, dict) and item.get("kind") == "caption"]
    if len(captions) != 1:
        raise ValueError("formal packaging requires one caption asset")
    caption = _manifest_asset(captions[0], job_root, "caption")
    sources = [item for item in source_manifest.get("sources", []) if isinstance(item, dict) and item.get("source_id") == product_source_id]
    if len(sources) != 1 or sources[0].get("kind") != "image":
        raise ValueError("formal packaging product source is not a registered image")
    source = sources[0]
    value = source.get("original_path")
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("invalid formal product source path")
    product = Path(value).resolve(strict=True)
    if product.stat().st_size != source.get("size_bytes") or sha256_file(product) != source.get("sha256"):
        raise ValueError("formal product source integrity mismatch")
    if product.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
        raise ValueError("formal product source must be JPG or PNG")
    return caption, product


def _formal_word_asset(asset_manifest: dict, caption_motion: dict, root: Path) -> Path:
    assets = [
        item for item in asset_manifest.get("assets", [])
        if isinstance(item, dict) and item.get("kind") == "word_timings"
    ]
    if len(assets) > 1:
        raise ValueError("formal word timings manifest mismatch")
    if assets:
        item = assets[0]
        if (
            caption_motion.get("word_timings_path") != item.get("file")
            or caption_motion.get("word_timings_sha256") != item.get("sha256")
        ):
            raise ValueError("formal word timings manifest mismatch")
        return _manifest_asset(item, root, "word timings")
    if not legacy_word_timings_allowed(root):
        raise ValueError("Audio Plan 1.1 requires word timings manifest asset")
    relative = "artifacts/05_assets_audio/word_timings.json"
    if caption_motion.get("word_timings_path") != relative:
        raise ValueError("formal word timings manifest mismatch")
    path = root / relative
    if not path.is_file() or caption_motion.get("word_timings_sha256") != sha256_file(path):
        raise ValueError("formal word timings integrity mismatch")
    return path


_DYNAMIC_EFFECT_FAMILIES = {
    "product.tracked_marker", "product.outline", "product.surface_sweep",
    "product.local_magnifier", "cta.generic_prompt",
}
_DYNAMIC_STICKER_EFFECTS = {
    "annotation.focus_circle", "annotation.direction_arrow",
    "atmosphere.highlight_sparkle", "cta.tap_hand_guide", "cta.discount_tag",
}
_DYNAMIC_STICKER_ANCHORS = {
    "top_left": ("left", "top"),
    "top_center": ("center", "top"),
    "top_right": ("right", "top"),
    "left_center": ("left", "center"),
    "center": ("center", "center"),
    "right_center": ("right", "center"),
    "bottom_left": ("left", "bottom"),
    "bottom_center": ("center", "bottom"),
    "bottom_right": ("right", "bottom"),
}


def _dynamic_bbox(value: object, canvas: dict) -> tuple[float, float, float, float]:
    if (
        not isinstance(value, dict) or set(value) != {"x", "y", "width", "height"}
        or not all(_valid_number(value.get(key)) for key in value)
        or value["width"] <= 0 or value["height"] <= 0
        or value["x"] < 0 or value["y"] < 0
        or value["x"] + value["width"] > 1 or value["y"] + value["height"] > 1
    ):
        raise ValueError("invalid dynamic packaging bbox")
    return (
        value["x"] * canvas["width"], value["y"] * canvas["height"],
        value["width"] * canvas["width"], value["height"] * canvas["height"],
    )


def _dynamic_bbox_at(
    keyframes: list[dict], at_us: int, canvas: dict,
) -> tuple[float, float, float, float]:
    parsed = []
    for keyframe in keyframes:
        observed_at = keyframe.get("at_us") if isinstance(keyframe, dict) else None
        if (
            not isinstance(observed_at, int) or isinstance(observed_at, bool)
            or observed_at < 0 or parsed and observed_at <= parsed[-1][0]
        ):
            raise ValueError("invalid tracked marker keyframes")
        parsed.append((observed_at, _dynamic_bbox(keyframe.get("bbox"), canvas)))
    if not parsed or at_us < parsed[0][0]:
        raise ValueError("tracked marker requires a bbox at or before decision start")
    for index, (observed_at, bbox) in enumerate(parsed):
        if observed_at == at_us or index == len(parsed) - 1:
            return bbox
        next_at, next_bbox = parsed[index + 1]
        if at_us < next_at:
            progress = (at_us - observed_at) / (next_at - observed_at)
            return tuple(
                current + (following - current) * progress
                for current, following in zip(bbox, next_bbox)
            )
    raise ValueError("invalid tracked marker keyframes")


def _sticker_bbox(
    anchor: object, target_keyframes: list[dict], at_us: int,
    canvas: dict, safe_area: dict,
) -> tuple[float, float, float, float]:
    if anchor is None:
        return _dynamic_bbox_at(target_keyframes, at_us, canvas)
    if anchor not in _DYNAMIC_STICKER_ANCHORS:
        raise ValueError("invalid approved sticker anchor")
    usable_width = canvas["width"] - safe_area["left"] - safe_area["right"]
    usable_height = canvas["height"] - safe_area["top"] - safe_area["bottom"]
    if usable_width <= 0 or usable_height <= 0:
        raise ValueError("invalid sticker safe area")
    size = min(canvas["width"] * 0.28, usable_width * 0.35, usable_height * 0.35)
    horizontal, vertical = _DYNAMIC_STICKER_ANCHORS[anchor]
    lefts = {
        "left": float(safe_area["left"]),
        "center": safe_area["left"] + (usable_width - size) / 2,
        "right": canvas["width"] - safe_area["right"] - size,
    }
    tops = {
        "top": float(safe_area["top"]),
        "center": safe_area["top"] + (usable_height - size) / 2,
        "bottom": canvas["height"] - safe_area["bottom"] - size,
    }
    x, y = lefts[horizontal], tops[vertical]
    if (
        x < safe_area["left"] or y < safe_area["top"]
        or x + size > canvas["width"] - safe_area["right"]
        or y + size > canvas["height"] - safe_area["bottom"]
    ):
        raise ValueError("invalid sticker safe coordinates")
    return x, y, size, size


def render_dynamic_packaging_layer(
    decisions: list[dict], canvas: dict, safe_area: dict, preview_url: str,
    asset_urls: dict[str, str],
) -> tuple[str, list[str], list[int]]:
    """Render only closed, current-variant structured packaging decisions."""
    if (
        not isinstance(decisions, list) or not all(isinstance(item, dict) for item in decisions)
        or not isinstance(canvas, dict) or set(canvas) != {"width", "height"}
        or not all(isinstance(canvas[key], int) and not isinstance(canvas[key], bool) and canvas[key] > 0 for key in canvas)
        or not isinstance(safe_area, dict) or set(safe_area) != {"top", "right", "bottom", "left"}
        or not all(isinstance(safe_area[key], int) and not isinstance(safe_area[key], bool) and safe_area[key] >= 0 for key in safe_area)
        or not isinstance(preview_url, str) or not preview_url
        or not isinstance(asset_urls, dict)
        or not all(isinstance(key, str) and isinstance(value, str) and value for key, value in asset_urls.items())
    ):
        raise ValueError("invalid dynamic packaging render inputs")
    active = [
        item for item in decisions
        if item.get("execution_status") in {"selected", "degraded"}
        and isinstance(item.get("safety"), dict)
        and item["safety"].get("status") != "failed"
    ]
    variants = {item.get("variant_id") for item in active}
    if len(variants) > 1 or any(not isinstance(value, str) or not value for value in variants):
        raise ValueError("dynamic packaging renderer requires one current variant")

    elements, calls, keyframes = [], [], []
    for index, decision in enumerate(active):
        effect_id = decision.get("effect_id")
        if effect_id not in _DYNAMIC_EFFECT_FAMILIES and effect_id not in _DYNAMIC_STICKER_EFFECTS:
            raise ValueError("unsupported structured dynamic packaging effect")
        start_us, end_us = decision.get("start_us"), decision.get("end_us")
        if (
            not isinstance(start_us, int) or isinstance(start_us, bool)
            or not isinstance(end_us, int) or isinstance(end_us, bool)
            or not 0 <= start_us < end_us
        ):
            raise ValueError("invalid dynamic packaging timing")
        start, end = start_us / 1_000_000, end_us / 1_000_000
        duration = end - start
        exit_duration = min(0.16, duration * 0.25)
        exit_start = end - exit_duration
        element_id = f"dynamic_{index:03d}"
        target = decision.get("target")
        target_keyframes = target.get("keyframes", []) if isinstance(target, dict) else []
        placement = decision.get("placement")
        placement_bbox = placement.get("bbox") if isinstance(placement, dict) else None

        if effect_id == "product.tracked_marker":
            if not target_keyframes:
                raise ValueError("tracked marker requires target keyframes")
            checkpoints = [
                start_us,
                *(item.get("at_us") for item in target_keyframes
                  if isinstance(item, dict) and start_us < item.get("at_us", -1) < end_us),
                end_us,
            ]
            boxes = [_dynamic_bbox_at(target_keyframes, at, canvas) for at in checkpoints]
            x, y, width, height = boxes[0]
            elements.append(
                f'<div id="{element_id}" data-effect-family="tracked-marker" '
                f'style="opacity:0;position:absolute;left:0;top:0;width:{width:.3f}px;height:{height:.3f}px;'
                f'transform-origin:top left;'
                f'border:6px solid var(--dynamic-accent);border-radius:50%;'
                f'box-sizing:border-box;filter:drop-shadow(0 0 12px var(--dynamic-outline))"></div>'
            )
            calls.append(
                f'tl.fromTo("#{element_id}", '
                f'{{ opacity: 0, x: {x:.3f}, y: {y:.3f}, scaleX: 1, scaleY: 1 }}, '
                f'{{ opacity: 1, x: {x:.3f}, y: {y:.3f}, scaleX: 1, scaleY: 1, '
                f'duration: {min(0.24, duration):.6f}, ease: "power2.out" }}, {start:.6f});'
            )
            for previous_at, at, (next_x, next_y, next_width, next_height) in zip(
                checkpoints, checkpoints[1:], boxes[1:],
            ):
                calls.append(
                    f'tl.to("#{element_id}", {{ x: {next_x:.3f}, y: {next_y:.3f}, '
                    f'scaleX: {next_width / width:.6f}, scaleY: {next_height / height:.6f}, '
                    f'duration: {(at - previous_at) / 1_000_000:.6f}, ease: "none" }}, '
                    f'{previous_at / 1_000_000:.6f});'
                )
                keyframes.append(round(at / 1000))
        elif effect_id in {"product.outline", "product.surface_sweep"}:
            if not isinstance(target, dict) or not isinstance(target.get("mask_path"), str):
                raise ValueError("mask renderer requires an approved mask")
            mask_url = asset_urls.get(target["mask_path"])
            if not mask_url:
                raise ValueError("mask renderer asset is unavailable")
            boxes = [item.get("bbox") for item in target_keyframes]
            if boxes and any(box != boxes[0] for box in boxes[1:]):
                raise ValueError("static mask cannot follow a moving target")
            escaped_mask = html.escape(mask_url, quote=True)
            if effect_id == "product.outline":
                elements.append(
                    f'<div id="{element_id}" data-effect-family="product-outline" data-static-mask="true" '
                    f'style="opacity:0;position:absolute;inset:0;background:rgba(255,255,255,.08);'
                    f'mask:url(\'{escaped_mask}\') center/100% 100%;mask-mode:luminance;'
                    f'-webkit-mask:url(\'{escaped_mask}\') center/100% 100%;'
                    f'filter:drop-shadow(0 0 7px var(--dynamic-outline)) '
                    f'drop-shadow(0 0 15px var(--dynamic-accent))"></div>'
                )
                calls.append(
                    f'tl.fromTo("#{element_id}", {{ opacity: 0 }}, '
                    f'{{ opacity: 1, duration: 0.28, ease: "power3.out" }}, {start:.6f});'
                )
            else:
                elements.append(
                    f'<div id="{element_id}" data-effect-family="surface-sweep" data-static-mask="true" '
                    f'style="opacity:0;position:absolute;inset:0;overflow:hidden;mask:url(\'{escaped_mask}\') center/100% 100%;'
                    f'-webkit-mask:url(\'{escaped_mask}\') center/100% 100%"><div data-layout-allow-overflow style="position:absolute;top:0;left:-35%;'
                    f'width:28%;height:100%;background:linear-gradient(90deg,transparent,rgba(255,255,255,.82),transparent);'
                    f'transform:skewX(-12deg)"></div></div>'
                )
                calls.extend([
                    f'tl.set("#{element_id}", {{ opacity: 1 }}, {start:.6f});',
                    f'tl.to("#{element_id} > div", {{ x: {canvas["width"] * 1.7:.3f}, duration: {duration:.6f}, ease: "power1.inOut" }}, {start:.6f});',
                ])
        elif effect_id == "product.local_magnifier":
            boxes = [item.get("bbox") for item in target_keyframes]
            if boxes and any(box != boxes[0] for box in boxes[1:]):
                raise ValueError("static magnifier cannot follow a moving target")
            bbox = target_keyframes[0].get("bbox") if target_keyframes else placement_bbox
            x, y, width, height = _dynamic_bbox(bbox, canvas)
            magnification = 2.0
            video_width = canvas["width"] * magnification
            video_height = canvas["height"] * magnification
            video_left = width / 2 - (x + width / 2) * magnification
            video_top = height / 2 - (y + height / 2) * magnification
            escaped_preview = html.escape(preview_url, quote=True)
            elements.append(
                f'<div id="{element_id}" data-effect-family="local-magnifier" style="opacity:0;position:absolute;'
                f'left:{x:.3f}px;top:{y:.3f}px;width:{width:.3f}px;height:{height:.3f}px;overflow:hidden;'
                f'border:5px solid var(--dynamic-outline);border-radius:30px;box-shadow:0 16px 38px rgba(0,0,0,.3)">'
                f'<video id="{element_id}_media" data-start="0" data-duration="{end:.6f}" data-track-index="{40 + index}" src="{escaped_preview}" '
                f'preload="metadata" muted playsinline style="position:absolute;width:{video_width:.3f}px;'
                f'height:{video_height:.3f}px;left:{video_left:.3f}px;top:{video_top:.3f}px;'
                f'object-fit:cover"></video></div>'
            )
            calls.append(
                f'tl.fromTo("#{element_id}", {{ opacity: 0, scale: 0.86 }}, '
                f'{{ opacity: 1, scale: 1, duration: 0.34, ease: "expo.out" }}, {start:.6f});'
            )
        elif effect_id == "cta.generic_prompt":
            source = decision.get("source_evidence")
            copy = source.get("cta_copy") if isinstance(source, dict) else None
            if not isinstance(copy, str) or not copy:
                raise ValueError("CTA renderer requires approved copy")
            elements.append(
                f'<div id="{element_id}" data-effect-family="cta-prompt" data-element-kind="cta_text" '
                f'style="opacity:0;position:absolute;left:{safe_area["left"]}px;right:{safe_area["right"]}px;'
                f'bottom:{safe_area["bottom"]}px;padding:22px 28px;border-radius:28px;background:var(--dynamic-primary);'
                f'color:var(--dynamic-text);font-size:46px;font-weight:900;line-height:1.05;text-align:center;'
                f'letter-spacing:-.03em">{html.escape(copy)}</div>'
            )
            entrance_duration = min(0.28, duration * 0.3)
            entrance_end = start + entrance_duration
            calls.append(
                f'tl.fromTo("#{element_id}", {{ opacity: 0, y: 30, scale: 0.9 }}, '
                f'{{ opacity: 1, y: 0, scale: 1, duration: {entrance_duration:.6f}, '
                f'ease: "expo.out" }}, {start:.6f});'
            )
            pulse_window = exit_start - entrance_end
            if pulse_window >= 0.08:
                pulse_duration = min(0.18, pulse_window / 2)
                calls.append(
                    f'tl.to("#{element_id}", {{ scale: 1.04, duration: {pulse_duration:.6f}, '
                    f'yoyo: true, repeat: 1, ease: "sine.inOut" }}, {entrance_end:.6f});'
                )
        else:
            sticker_url = asset_urls.get(effect_id)
            if not sticker_url:
                raise ValueError("approved sticker asset is unavailable")
            anchor = placement.get("anchor") if isinstance(placement, dict) else None
            x, y, width, height = _sticker_bbox(
                anchor, target_keyframes, start_us, canvas, safe_area,
            )
            elements.append(
                f'<video id="{element_id}" data-effect-family="sticker-fallback" data-preset-id="{effect_id}" '
                f'data-start="{start:.6f}" data-duration="{duration:.6f}" data-track-index="{60 + index}" '
                f'src="{html.escape(sticker_url, quote=True)}" preload="metadata" muted playsinline '
                f'style="opacity:0;position:absolute;left:{x:.3f}px;top:{y:.3f}px;width:{width:.3f}px;'
                f'height:{height:.3f}px;object-fit:contain"></video>'
            )
            calls.append(
                f'tl.fromTo("#{element_id}", {{ opacity: 0, scale: 0.88 }}, '
                f'{{ opacity: 1, scale: 1, duration: 0.24, ease: "back.out(1.7)" }}, {start:.6f});'
            )
        calls.extend([
            f'tl.to("#{element_id}", {{ opacity: 0, duration: {exit_duration:.6f}, '
            f'ease: "power2.in" }}, {exit_start:.6f});',
            f'tl.set("#{element_id}", {{ opacity: 0 }}, {end:.6f});',
        ])
        keyframes.extend([round(start_us / 1000), round(end_us / 1000)])
    return "".join(elements), calls, sorted(set(keyframes))


def render_transition_motion_layer(
    decisions: list[dict], timeline: dict, canvas: dict, preview_url: str,
    source_urls: dict[str, str],
) -> tuple[str, list[str], list[int]]:
    """Render only the closed transition catalog without touching the main track."""
    if (
        not isinstance(decisions, list) or not all(isinstance(item, dict) for item in decisions)
        or not isinstance(timeline, dict)
        or not isinstance(canvas, dict) or set(canvas) != {"width", "height"}
        or not all(isinstance(canvas[key], int) and not isinstance(canvas[key], bool) and canvas[key] > 0 for key in canvas)
        or not isinstance(preview_url, str) or not preview_url
        or not isinstance(source_urls, dict)
        or not all(isinstance(key, str) and isinstance(value, str) and value for key, value in source_urls.items())
    ):
        raise ValueError("invalid transition render inputs")
    duration_us = timeline.get("duration_us")
    if not isinstance(duration_us, int) or isinstance(duration_us, bool) or duration_us <= 0:
        raise ValueError("invalid transition timeline")
    tracks = [
        track for track in timeline.get("tracks", [])
        if isinstance(track, dict) and track.get("type") == "video"
    ]
    segments = tracks[0].get("segments", []) if len(tracks) == 1 else []
    by_id = {
        segment.get("segment_id"): segment
        for segment in segments if isinstance(segment, dict)
    }
    if len(by_id) != len(segments):
        raise ValueError("invalid transition timeline")

    elements, calls, keyframes = [], [], []
    for index, decision in enumerate(decisions):
        preset_id = decision.get("preset_id")
        state = decision.get("state")
        if state == "cancelled":
            continue
        if preset_id == "cut.hard":
            if decision.get("render_mode") != "hard_cut":
                raise ValueError("invalid transition render mode")
            continue
        if preset_id not in _TRANSITION_RENDER_MODES or state not in {"selected", "downgraded"}:
            raise ValueError("unsupported transition preset")
        if decision.get("render_mode") != _TRANSITION_RENDER_MODES[preset_id]:
            raise ValueError("invalid transition render mode")
        safety = decision.get("safety")
        if (
            not isinstance(safety, dict) or safety.get("critical_event") is not False
            or safety.get("occupied_regions") != []
        ):
            raise ValueError("unsafe transition decision")
        start_us, end_us = decision.get("start_us"), decision.get("end_us")
        if (
            not isinstance(start_us, int) or isinstance(start_us, bool)
            or not isinstance(end_us, int) or isinstance(end_us, bool)
            or not 0 <= start_us < end_us <= duration_us
        ):
            raise ValueError("invalid transition timing")
        start, duration = start_us / 1_000_000, (end_us - start_us) / 1_000_000
        element_id = f"transition_{index:03d}"
        preset_attr = html.escape(preset_id, quote=True)

        if decision["render_mode"] in {"opening_reveal", "single_cut_overlay"}:
            styles = {
                "opening.focus_reveal": "inset:0;backdrop-filter:blur(18px)",
                "cut.flash_white": "inset:0;background:var(--transition-flash)",
                "cut.dip_black": "inset:0;background:#000000",
                "cut.radial_burst": "left:50%;top:50%;width:140%;aspect-ratio:1;border:18px solid var(--transition-accent);border-radius:50%;transform:translate(-50%,-50%)",
                "cut.brush_wipe": "inset:-20%;background:linear-gradient(105deg,rgba(0,0,0,0) 25%,var(--transition-primary) 45%,var(--transition-accent) 55%,rgba(0,0,0,0) 75%)",
            }
            elements.append(
                f'<div id="{element_id}" data-transition-preset="{preset_attr}" data-layout-ignore '
                f'style="opacity:0;position:absolute;{styles[preset_id]}"></div>'
            )
            if preset_id == "opening.focus_reveal":
                calls.append(
                    f'tl.fromTo("#{element_id}", {{ opacity: 1, scale: 1.08, backdropFilter: "blur(18px)" }}, '
                    f'{{ opacity: 0, scale: 1, backdropFilter: "blur(0px)", duration: {duration:.6f}, ease: "power1.out" }}, {start:.6f});'
                )
            elif preset_id in {"cut.flash_white", "cut.dip_black"}:
                half = duration / 2
                calls.extend([
                    f'tl.fromTo("#{element_id}", {{ opacity: 0 }}, {{ opacity: 1, duration: {half:.6f}, ease: "power2.in" }}, {start:.6f});',
                    f'tl.to("#{element_id}", {{ opacity: 0, duration: {half:.6f}, ease: "power2.out" }}, {start + half:.6f});',
                ])
            elif preset_id == "cut.radial_burst":
                calls.append(
                    f'tl.fromTo("#{element_id}", {{ opacity: 1, scale: 0.08 }}, '
                    f'{{ opacity: 0, scale: 1.35, duration: {duration:.6f}, ease: "expo.out" }}, {start:.6f});'
                )
            else:
                direction = -120 if decision.get("direction") in {"right", "down"} else 120
                axis = "xPercent" if decision.get("direction") in {"left", "right"} else "yPercent"
                calls.append(
                    f'tl.fromTo("#{element_id}", {{ opacity: 1, {axis}: {direction} }}, '
                    f'{{ opacity: 1, {axis}: {-direction}, duration: {duration:.6f}, ease: "power3.inOut" }}, {start:.6f});'
                )
        else:
            source_ids = decision.get("source_segment_ids")
            if not isinstance(source_ids, list) or len(source_ids) != 2:
                raise ValueError("dual-shot transition requires adjacent sources")
            left_id = source_ids[0]
            left = by_id.get(left_id)
            source_url = source_urls.get(left_id)
            if not isinstance(left, dict) or not source_url:
                raise ValueError("dual-shot transition source is unavailable")
            source_range = left.get("source_range")
            media_start_us = source_range.get("end_us") if isinstance(source_range, dict) else 0
            if not isinstance(media_start_us, int) or isinstance(media_start_us, bool) or media_start_us < 0:
                raise ValueError("invalid transition source range")
            anchor_us = decision.get("anchor_us")
            if not isinstance(anchor_us, int) or isinstance(anchor_us, bool) or anchor_us < 0:
                raise ValueError("invalid transition anchor")
            incoming_id, outgoing_id = f"{element_id}_incoming", f"{element_id}_outgoing"
            common = f'data-start="{start:.6f}" data-duration="{duration:.6f}" muted playsinline preload="metadata"'
            elements.extend([
                f'<video id="{incoming_id}" data-transition-preset="{preset_attr}" {common} '
                f'data-media-start="{anchor_us / 1_000_000:.6f}" data-track-index="{80 + index * 2}" '
                f'src="{html.escape(preview_url, quote=True)}" style="opacity:0;position:absolute;inset:0;width:100%;height:100%;object-fit:cover;z-index:1"></video>',
                f'<video id="{outgoing_id}" data-transition-preset="{preset_attr}" data-transition-source="{html.escape(left_id, quote=True)}" {common} '
                f'data-media-start="{media_start_us / 1_000_000:.6f}" data-track-index="{81 + index * 2}" '
                f'src="{html.escape(source_url, quote=True)}" style="opacity:1;position:absolute;inset:0;width:100%;height:100%;object-fit:cover;z-index:2"></video>',
            ])
            if preset_id == "cut.directional_whip":
                offset = canvas["width"] if decision.get("direction") in {"left", "right"} else canvas["height"]
                axis = "x" if decision.get("direction") in {"left", "right"} else "y"
                sign = -1 if decision.get("direction") in {"left", "up"} else 1
                calls.extend([
                    f'tl.to("#{outgoing_id}", {{ opacity: 0, {axis}: {sign * offset}, duration: {duration:.6f}, ease: "power3.in" }}, {start:.6f});',
                    f'tl.fromTo("#{incoming_id}", {{ opacity: 0, {axis}: {-sign * offset} }}, {{ opacity: 1, {axis}: 0, duration: {duration:.6f}, ease: "power3.out" }}, {start:.6f});',
                ])
            elif preset_id == "cut.soft_dissolve":
                calls.extend([
                    f'tl.to("#{outgoing_id}", {{ opacity: 0, duration: {duration:.6f}, ease: "sine.inOut" }}, {start:.6f});',
                    f'tl.fromTo("#{incoming_id}", {{ opacity: 0 }}, {{ opacity: 1, duration: {duration:.6f}, ease: "sine.inOut" }}, {start:.6f});',
                ])
            elif preset_id == "cut.spin":
                rotation = 22 if decision.get("direction") == "clockwise" else -22
                calls.extend([
                    f'tl.to("#{outgoing_id}", {{ opacity: 0, rotation: {rotation}, scale: 1.2, duration: {duration:.6f}, ease: "power3.in" }}, {start:.6f});',
                    f'tl.fromTo("#{incoming_id}", {{ opacity: 0, rotation: {-rotation}, scale: 0.8 }}, {{ opacity: 1, rotation: 0, scale: 1, duration: {duration:.6f}, ease: "power3.out" }}, {start:.6f});',
                ])
            elif preset_id == "cut.diagonal_wipe":
                polygon = "polygon(100% 0%,100% 0%,100% 0%)" if decision.get("direction") == "right" else "polygon(0% 0%,0% 0%,0% 0%)"
                calls.extend([
                    f'tl.to("#{outgoing_id}", {{ opacity: 0, duration: {duration:.6f}, ease: "power3.inOut" }}, {start:.6f});',
                    f'tl.fromTo("#{incoming_id}", {{ opacity: 1, clipPath: "{polygon}" }}, {{ opacity: 1, clipPath: "polygon(0% 0%,100% 0%,100% 100%,0% 100%)", duration: {duration:.6f}, ease: "power3.inOut" }}, {start:.6f});',
                ])
            else:
                scale = 1.45 if decision.get("direction") == "in" else 0.65
                calls.extend([
                    f'tl.to("#{outgoing_id}", {{ opacity: 0, scale: {scale}, duration: {duration:.6f}, ease: "expo.in" }}, {start:.6f});',
                    f'tl.fromTo("#{incoming_id}", {{ opacity: 0, scale: {2 - scale:.2f} }}, {{ opacity: 1, scale: 1, duration: {duration:.6f}, ease: "expo.out" }}, {start:.6f});',
                ])
        keyframes.extend([round(start_us / 1000), round(end_us / 1000)])
    return "".join(elements), calls, sorted(set(keyframes))


def _canonical_sha256(value: object) -> str:
    try:
        canonical = json.dumps(
            value, ensure_ascii=False, allow_nan=False,
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("invalid structured dynamic packaging decisions") from error
    return hashlib.sha256(canonical).hexdigest()


def _formal_dynamic_inputs(
    root: Path, dynamic: dict, variant_id: str,
) -> tuple[list[dict], dict[str, Path], dict[str, str], dict[str, str]]:
    expected_keys = {
        "track_id", "state", "mode", "catalog_id", "catalog_sha256",
        "observations_path", "observations_sha256", "seed", "decisions",
    }
    if (
        not isinstance(dynamic, dict) or set(dynamic) != expected_keys
        or dynamic.get("track_id") != "dynamic_packaging"
        or dynamic.get("mode") != "structured_v1"
        or dynamic.get("catalog_id") != "tiktok_dynamic_packaging_v1"
        or dynamic.get("catalog_sha256") != sha256_file(DYNAMIC_PACKAGING_CATALOG_PATH)
        or dynamic.get("observations_path")
        != "artifacts/07_compose/dynamic_packaging_observations.json"
        or not isinstance(dynamic.get("decisions"), list)
    ):
        raise ValueError("structured dynamic packaging is required for formal rendering")
    observations_path = root / dynamic["observations_path"]
    if (
        observations_path.is_symlink() or not observations_path.is_file()
        or dynamic.get("observations_sha256") != sha256_file(observations_path)
    ):
        raise ValueError("formal dynamic observations integrity mismatch")
    load_dynamic_packaging_observations(root)
    decisions = [
        item for item in dynamic["decisions"]
        if isinstance(item, dict) and item.get("variant_id") == variant_id
    ]
    if any(not isinstance(item, dict) for item in dynamic["decisions"]):
        raise ValueError("invalid structured dynamic packaging decisions")

    copies, urls = {}, {}

    def bind(logical: str, source: Path, expected_sha256: object = None) -> None:
        source = source.resolve(strict=True)
        if not source.is_file() or source.is_symlink():
            raise ValueError("invalid formal dynamic packaging asset")
        digest = sha256_file(source)
        if expected_sha256 is not None and digest != expected_sha256:
            raise ValueError("formal dynamic packaging asset hash mismatch")
        name = f"{digest}{source.suffix.lower()}"
        copies[name] = source
        urls[logical] = f"assets/{name}"

    active = [
        item for item in decisions
        if item.get("execution_status") in {"selected", "degraded"}
        and isinstance(item.get("safety"), dict)
        and item["safety"].get("status") != "failed"
    ]
    for decision in active:
        target = decision.get("target")
        if decision.get("effect_id") in {"product.outline", "product.surface_sweep"}:
            relative = target.get("mask_path") if isinstance(target, dict) else None
            if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
                raise ValueError("invalid formal dynamic mask path")
            mask = (root / relative).resolve()
            try:
                mask.relative_to(root.resolve())
            except ValueError:
                raise ValueError("invalid formal dynamic mask path") from None
            bind(relative, mask, target.get("mask_sha256"))

    sticker_ids = {
        item.get("effect_id") for item in active
        if item.get("effect_id") in _DYNAMIC_STICKER_EFFECTS
    }
    if sticker_ids:
        catalog = _load_object(_STICKER_CATALOG_PATH, "approved sticker catalog")
        entries = catalog.get("presets")
        if not isinstance(entries, list):
            raise ValueError("invalid approved sticker catalog")
        for effect_id in sorted(sticker_ids):
            matches = [
                item for item in entries
                if isinstance(item, dict) and item.get("preset_id") == effect_id
                and item.get("status") == "approved"
            ]
            if len(matches) != 1:
                raise ValueError("approved sticker preset is unavailable")
            preset_path = (_STICKER_CATALOG_PATH.parent / matches[0].get("path", "")).resolve()
            try:
                preset_path.relative_to(_STICKER_CATALOG_PATH.parent.resolve())
            except ValueError:
                raise ValueError("invalid approved sticker preset path") from None
            preset = _load_object(preset_path, "approved sticker preset")
            alpha_name = preset.get("assets", {}).get("alpha_video")
            expected = preset.get("sha256", {}).get(alpha_name)
            if preset.get("preset_id") != effect_id or not isinstance(alpha_name, str):
                raise ValueError("invalid approved sticker preset")
            bind(effect_id, preset_path.parent / alpha_name, expected)
    return decisions, copies, urls, {
        "dynamic_catalog": sha256_file(DYNAMIC_PACKAGING_CATALOG_PATH),
        "dynamic_observations": sha256_file(observations_path),
        "dynamic_decisions": _canonical_sha256(decisions),
    }


def _formal_transition_inputs(
    root: Path, transition: dict, timeline: dict, variant_id: str,
    source_manifest: dict,
) -> tuple[list[dict], dict[str, Path], dict[str, str], dict[str, str]]:
    expected_keys = {
        "track_id", "state", "mode", "catalog_id", "catalog_sha256",
        "observations_path", "observations_sha256", "seed", "decisions",
    }
    if (
        not isinstance(transition, dict) or set(transition) != expected_keys
        or transition.get("track_id") != "transition_motion"
        or transition.get("mode") != "structured_v1"
        or transition.get("catalog_id") != "tiktok_transition_motion_v1"
        or transition.get("catalog_sha256") != sha256_file(TRANSITION_CATALOG_PATH)
        or transition.get("observations_path")
        != "artifacts/07_compose/transition_observations.json"
        or not isinstance(transition.get("decisions"), list)
        or any(not isinstance(item, dict) for item in transition["decisions"])
    ):
        raise ValueError("structured transition motion is required for formal rendering")
    observations_path = root / transition["observations_path"]
    if (
        observations_path.is_symlink() or not observations_path.is_file()
        or transition.get("observations_sha256") != sha256_file(observations_path)
    ):
        raise ValueError("formal transition observations integrity mismatch")
    observations = load_transition_observations(root)
    current_observations = {
        "version": observations["version"],
        "observations": [
            item for item in observations["observations"]
            if item.get("variant_id") == variant_id
        ],
    }
    decisions = [
        item for item in transition["decisions"]
        if item.get("variant_id") == variant_id
    ]
    expected = plan_transition_motion(
        variant_id, timeline, current_observations,
        load_transition_catalog(), transition.get("seed"),
    )
    if decisions != expected:
        raise ValueError("formal transition handle or decision mismatch")

    tracks = [
        track for track in timeline.get("tracks", [])
        if isinstance(track, dict) and track.get("type") == "video"
    ]
    if len(tracks) != 1 or not isinstance(tracks[0].get("segments"), list):
        raise ValueError("formal transition source timeline mismatch")
    segments = sorted(
        tracks[0]["segments"], key=lambda item: item.get("timeline_range", {}).get("start_us", -1),
    )
    positions = {
        item.get("segment_id"): index for index, item in enumerate(segments)
        if isinstance(item, dict)
    }
    sources = source_manifest.get("sources") if isinstance(source_manifest, dict) else None
    if len(positions) != len(segments) or not isinstance(sources, list):
        raise ValueError("formal transition source timeline mismatch")
    observations_by_anchor = {
        item["anchor_id"]: item for item in current_observations["observations"]
    }
    copies, urls, source_records, duration_cache = {}, {}, [], {}
    rendered = []
    for decision in decisions:
        enriched = copy.deepcopy(decision)
        if decision.get("render_mode") == "dual_shot_blend" and decision.get("state") in {"selected", "downgraded"}:
            source_ids = decision.get("source_segment_ids")
            if not isinstance(source_ids, list) or len(source_ids) != 2:
                raise ValueError("formal transition source adjacency mismatch")
            left_index = positions.get(source_ids[0])
            right_index = positions.get(source_ids[1])
            if left_index is None or right_index != left_index + 1:
                raise ValueError("formal transition source adjacency mismatch")
            left, right = segments[left_index], segments[right_index]
            left_timeline, right_timeline = left.get("timeline_range"), right.get("timeline_range")
            source_range = left.get("source_range")
            anchor_us = decision.get("anchor_us")
            transition_duration_us = decision.get("end_us") - decision.get("start_us")
            observation = observations_by_anchor.get(decision.get("anchor_id"))
            handles = observation.get("handles") if isinstance(observation, dict) else None
            if (
                not isinstance(left_timeline, dict) or not isinstance(right_timeline, dict)
                or not isinstance(source_range, dict) or not isinstance(handles, dict)
                or left_timeline.get("end_us") != anchor_us
                or right_timeline.get("start_us") != anchor_us
                or right_timeline.get("end_us", 0) - anchor_us < transition_duration_us
                or not isinstance(handles.get("outgoing_tail_us"), int)
                or handles["outgoing_tail_us"] < transition_duration_us
                or not isinstance(source_range.get("end_us"), int)
            ):
                raise ValueError("formal transition source handle mismatch")
            provenance = left.get("provenance")
            source_id = provenance.get("source_id") if isinstance(provenance, dict) else None
            matches = [
                item for item in sources
                if isinstance(item, dict) and item.get("source_id") == source_id
            ]
            if len(matches) != 1 or matches[0].get("kind") != "video":
                raise ValueError("formal transition source is not registered video")
            manifest_source = matches[0]
            value = manifest_source.get("original_path")
            if not isinstance(value, str) or not Path(value).is_absolute():
                raise ValueError("formal transition source path mismatch")
            try:
                source = Path(value).resolve(strict=True)
            except OSError as error:
                raise ValueError("formal transition source path mismatch") from error
            digest = sha256_file(source)
            if (
                source.is_symlink() or not source.is_file()
                or source.stat().st_size != manifest_source.get("size_bytes")
                or digest != manifest_source.get("sha256")
                or provenance.get("source_fingerprint") != digest
            ):
                raise ValueError("formal transition source integrity mismatch")
            if source not in duration_cache:
                try:
                    probed = subprocess.run([
                        "ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "json", str(source),
                    ], capture_output=True, text=True, check=False, timeout=30, shell=False)
                    seconds = float(json.loads(probed.stdout)["format"]["duration"])
                except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    raise ValueError("formal transition source duration probe failed") from error
                if probed.returncode != 0 or not math.isfinite(seconds) or seconds <= 0:
                    raise ValueError("formal transition source duration probe failed")
                duration_cache[source] = round(seconds * 1_000_000)
            required_end_us = source_range["end_us"] + transition_duration_us
            if required_end_us > duration_cache[source]:
                raise ValueError("formal transition source handle exceeds media")
            name = f"{digest}{source.suffix.lower()}"
            copies[name] = source
            urls[source_ids[0]] = f"assets/{name}"
            enriched["handles"] = copy.deepcopy(handles)
            source_records.append({
                "segment_id": source_ids[0], "source_id": source_id,
                "original_path": str(source), "size_bytes": source.stat().st_size,
                "sha256": digest, "copy_sha256": digest, "copy_name": name,
                "source_end_us": source_range["end_us"],
                "outgoing_tail_us": handles["outgoing_tail_us"],
                "probed_duration_us": duration_cache[source],
            })
        rendered.append(enriched)
    return rendered, copies, urls, {
        "transition_catalog": sha256_file(TRANSITION_CATALOG_PATH),
        "transition_observations": sha256_file(observations_path),
        "transition_decisions": _canonical_sha256(decisions),
        "transition_sources": _canonical_sha256(source_records),
    }


def _formal_html(
    style: dict,
    timeline: dict,
    groups: list[dict],
    assignment: dict,
    preview_url: str,
    dynamic_decisions: list[dict],
    dynamic_asset_urls: dict[str, str],
    transition_decisions: list[dict],
    transition_source_urls: dict[str, str],
    width: int,
    height: int,
    duration_us: int,
    layers: tuple[str, ...],
) -> tuple[str, list[int]]:
    colors, safe = style["colors"], style["safe_area"]
    caption_html, calls, keyframes = render_caption_layer(
        groups, assignment, {"width": width, "height": height}, safe,
    )
    dynamic = ""
    if "dynamic_packaging" in layers:
        dynamic, dynamic_calls, dynamic_keyframes = render_dynamic_packaging_layer(
            dynamic_decisions, {"width": width, "height": height}, safe,
            preview_url, dynamic_asset_urls,
        )
        calls.extend(dynamic_calls)
        keyframes.extend(dynamic_keyframes)
    transition = ""
    if "transition_motion" in layers:
        transition, transition_calls, transition_keyframes = render_transition_motion_layer(
            transition_decisions, timeline,
            {"width": width, "height": height}, preview_url,
            transition_source_urls,
        )
        calls.extend(transition_calls)
        keyframes.extend(transition_keyframes)
    css = f"""
html,body{{margin:0;width:{width}px;height:{height}px;overflow:hidden;background:{colors['background']};font-family:"{style['font_family']}"}}
#formal_preview{{position:relative;width:{width}px;height:{height}px;overflow:hidden;background:{colors['background']}}}
#base_video{{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}}
.layer{{position:absolute;inset:0;pointer-events:none}}
#caption_motion{{z-index:30}}
#transition_motion{{z-index:25}}
#transition_motion{{--transition-background:{colors['background']};--transition-primary:{colors['primary']};--transition-accent:{colors['accent']};--transition-flash:{colors['caption_outline']}}}
#dynamic_packaging{{z-index:20;--dynamic-primary:{colors['primary']};--dynamic-accent:{colors['accent']};--dynamic-outline:{colors['caption_outline']};--dynamic-text:{colors['caption_outline']}}}
"""
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Formal Packaging Preview</title><style>{css}</style></head><body>
<div id="formal_preview" data-composition-id="formal_preview" data-start="0" data-duration="{duration_us / 1_000_000:.6f}" data-width="{width}" data-height="{height}">
<video id="base_video" data-start="0" data-duration="{duration_us / 1_000_000:.6f}" data-track-index="0" src="{html.escape(preview_url, quote=True)}" preload="metadata" muted playsinline></video>
<audio id="base_audio" data-start="0" data-duration="{duration_us / 1_000_000:.6f}" data-track-index="1" src="{html.escape(preview_url, quote=True)}" preload="metadata" data-volume="1"></audio>
{f'<div id="dynamic_packaging" class="layer">{dynamic}</div>' if "dynamic_packaging" in layers else ''}{f'<div id="transition_motion" class="layer">{transition}</div>' if "transition_motion" in layers else ''}<div id="caption_motion" class="layer">{caption_html}</div></div>
<script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script><script>
window.__timelines=window.__timelines||{{}};const tl=gsap.timeline({{paused:true}});{"".join(calls)}window.__timelines["formal_preview"]=tl;
</script></body></html>''', sorted(set(keyframes))


def _build_formal_hyperframes_project(
    packaging_path: Path,
    style_path: Path,
    output_dir: Path,
    *,
    timeline_path: Path,
    timings_path: Path,
    asset_manifest_path: Path,
    source_manifest_path: Path,
    preview_path: Path,
    fps: int = None,
    layers: tuple[str, ...] = tuple(_FORMAL_LEGACY_LAYERS),
) -> dict:
    paths = [Path(value) for value in (packaging_path, style_path, timeline_path, timings_path, asset_manifest_path, source_manifest_path, preview_path)]
    packaging_path, style_path, timeline_path, timings_path, asset_manifest_path, source_manifest_path, preview_path = paths
    packaging = _load_object(packaging_path, "formal packaging")
    if packaging.get("packaging_plan_sha256") != packaging_plan_sha256(packaging):
        raise ValueError("formal packaging plan hash mismatch")
    preset = _formal_preset(packaging, layers)
    style_payload = _load_object(style_path, "formal visual style")
    style = _formal_style(style_payload)
    root = source_manifest_path.parent.parent if source_manifest_path.parent.name == "inputs" else source_manifest_path.parent
    job = _load_object(
        _formal_job_file(root, "job.json", "job.json", "job"), "formal job",
    )
    job_canvas, job_fps = _formal_job_canvas_fps(job)
    if fps is not None and fps != job_fps:
        raise ValueError("formal timeline does not match current Job canvas or fps")
    timeline = _load_object(timeline_path, "formal timeline")
    width, height, duration_us, fps = _formal_timeline(
        timeline, job_canvas, job_fps,
    )
    timings = _formal_timings(_load_object(timings_path, "formal timings"), duration_us)
    assets = _load_object(asset_manifest_path, "formal asset manifest")
    sources = _load_object(source_manifest_path, "formal source manifest")
    _formal_assets(assets, sources, preset["parameters"]["product_source_id"], root)
    caption_motion = packaging["caption_motion"]
    if caption_motion.get("catalog_sha256") != sha256_file(CATALOG_PATH):
        raise ValueError("formal caption catalog hash mismatch")
    assignments = caption_motion.get("assignments")
    variant_id = timeline.get("video_id")
    assignment = next((
        item for item in assignments if item.get("variant_id") == variant_id
    ), None) if isinstance(assignments, list) else None
    if assignment is None or sum(
        item.get("variant_id") == variant_id for item in assignments
    ) != 1:
        raise ValueError("formal caption assignment identity mismatch")
    word_path = _formal_word_asset(assets, caption_motion, root)
    voices = [item for item in assets.get("assets", []) if item.get("kind") == "voice"]
    if len(voices) != 1:
        raise ValueError("formal packaging requires one voice asset")
    _manifest_asset(voices[0], root, "voice")
    script_path = root / "artifacts/03_script/script.json"
    if not script_path.is_file():
        script_path = root / "scripts/script.json"
    script = _load_object(script_path, "formal script")
    script_segments = script.get("segments")
    if (
        not isinstance(script_segments, list)
        or len(script_segments) != len(timings)
        or any(
            not isinstance(script_segment, dict)
            or script_segment.get("segment_id") != timing_segment["segment_id"]
            or script_segment.get("text") != timing_segment["text"]
            or not isinstance(script_segment.get("role"), str)
            or (
                timing_segment.get("role") is not None
                and timing_segment["role"] != script_segment["role"]
            )
            for script_segment, timing_segment in zip(script_segments, timings)
        )
    ):
        raise ValueError("formal timings do not match approved script")
    timed_segments = [
        {**timing_segment, "role": script_segment["role"]}
        for timing_segment, script_segment in zip(timings, script_segments)
    ]
    words = load_formal_words(
        word_path, {"segments": timed_segments},
        expected_audio_sha256=voices[0]["sha256"],
        expected_script_sha256=sha256_file(script_path),
    )
    groups = build_caption_groups(timed_segments, words, assignment["preset_id"])
    preview_path = preview_path.resolve(strict=True)
    if not preview_path.is_file() or preview_path.suffix.lower() != ".mp4":
        raise ValueError("formal base preview must be MP4")
    preview_name = f"{sha256_file(preview_path)}{preview_path.suffix.lower()}"
    copies = {preview_name: preview_path}
    decisions, dynamic_urls, dynamic_hashes = [], {}, {}
    if "dynamic_packaging" in layers:
        decisions, dynamic_copies, dynamic_urls, dynamic_hashes = _formal_dynamic_inputs(
            root, packaging.get("dynamic_packaging"), variant_id,
        )
        copies.update(dynamic_copies)
    transition_decisions, transition_urls, transition_hashes = [], {}, {}
    if "transition_motion" in layers:
        (
            transition_decisions, transition_copies,
            transition_urls, transition_hashes,
        ) = _formal_transition_inputs(
            root, packaging.get("transition_motion"), timeline, variant_id, sources,
        )
        copies.update(transition_copies)
    project, keyframes = _formal_html(
        style, timeline, groups, assignment, f"assets/{preview_name}",
        decisions, dynamic_urls, transition_decisions, transition_urls,
        width, height, duration_us, layers,
    )
    output_dir = Path(output_dir)
    _preflight_output(packaging_path, style_path, output_dir, copies)
    old_owned = _old_owned_assets(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    asset_hashes = _replace_assets(output_dir, copies, old_owned)
    index_path, design_path = output_dir / "index.html", output_dir / "DESIGN.md"
    caption_overrides_path = output_dir / "caption-overrides.json"
    atomic_write_text(index_path, project)
    atomic_write_text(design_path, _design(style))
    # HyperFrames 0.7.86 requests this optional project file during headless
    # validation; an explicit empty object keeps validation fail-closed without
    # permitting Job-authored caption overrides.
    atomic_write_json(caption_overrides_path, {})
    report = {
        "status": "generated",
        "layers": list(layers),
        "rendered_layers": list(layers),
        "preset": preset,
        "canvas": {"width": width, "height": height},
        "fps": fps,
        "duration_us": duration_us,
        "safe_area": style["safe_area"],
        "keyframe_ms": keyframes,
        "input_sha256": {
            "packaging_plan": packaging["packaging_plan_sha256"], "timeline": sha256_file(timeline_path),
            "timings": sha256_file(timings_path), "asset_manifest": sha256_file(asset_manifest_path),
            "source_manifest": sha256_file(source_manifest_path), "visual_style": sha256_file(style_path),
            "base_preview": sha256_file(preview_path),
            "word_timings": sha256_file(word_path), "catalog": sha256_file(CATALOG_PATH),
            "assignment": hashlib.sha256(json.dumps(
                assignment, ensure_ascii=False, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest(),
            **dynamic_hashes, **transition_hashes,
        },
        "artifacts": {
            "index_html_sha256": sha256_file(index_path),
            "design_sha256": sha256_file(design_path),
            "caption_overrides_sha256": sha256_file(caption_overrides_path),
        },
        "asset_sha256": asset_hashes,
        "fingerprint_status": "verified",
        "capabilities": {layer: "pending_verification" for layer in layers},
        "unsupported": [],
    }
    atomic_write_json(output_dir / "verification.json", report)
    return report


def build_hyperframes_project(
    packaged_path: Path,
    style_path: Path,
    output_dir: Path,
    *,
    timeline_path: Path = None,
    timings_path: Path = None,
    asset_manifest_path: Path = None,
    source_manifest_path: Path = None,
    preview_path: Path = None,
    fps: int = None,
    layers: tuple[str, ...] = None,
) -> dict:
    formal = (timeline_path, timings_path, asset_manifest_path, source_manifest_path, preview_path)
    if any(value is not None for value in formal):
        if any(value is None for value in formal):
            raise ValueError("formal HyperFrames inputs must be complete")
        if layers is None:
            payload = _load_object(Path(packaged_path), "formal packaging")
            layers = tuple(
                _FORMAL_LAYERS
                if isinstance(payload.get("transition_motion"), dict)
                else _FORMAL_LEGACY_LAYERS
            )
        if not isinstance(layers, tuple) or layers not in _FORMAL_LAYER_SETS:
            raise ValueError("invalid formal HyperFrames layers")
        return _build_formal_hyperframes_project(
            packaged_path, style_path, output_dir, timeline_path=timeline_path,
            timings_path=timings_path, asset_manifest_path=asset_manifest_path,
            source_manifest_path=source_manifest_path, preview_path=preview_path, fps=fps,
            layers=layers,
        )
    if layers not in (None, tuple(_FORMAL_LEGACY_LAYERS)):
        raise ValueError("layers are only supported for formal HyperFrames inputs")
    return _build_legacy_hyperframes_project(packaged_path, style_path, output_dir)


def _formal_job_file(job_dir: Path, relative: object, expected: str, label: str) -> Path:
    if relative != expected or not isinstance(relative, str):
        raise ValueError(f"formal {label} path mismatch")
    path = Path(job_dir).joinpath(*relative.split("/"))
    root = Path(job_dir).resolve()
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError) as error:
        raise ValueError(f"formal {label} path mismatch") from error
    if not resolved.is_file() or path.is_symlink():
        raise ValueError(f"formal {label} path mismatch")
    return resolved


def verify_formal_packaging(packaging, *, job_dir: Path = None) -> dict:
    payload = _load_object(Path(packaging), "formal packaging") if isinstance(packaging, (str, Path)) else packaging
    if not isinstance(payload, dict):
        raise ValueError("invalid formal packaging")
    transition = payload.get("transition_motion")
    formal_layers = (
        _FORMAL_LAYERS if isinstance(transition, dict) else _FORMAL_LEGACY_LAYERS
    )
    for layer in formal_layers:
        if not isinstance(payload.get(layer), dict) or payload[layer].get("state") != "portable_verified":
            raise ValueError(f"{layer} is not portable_verified")
    dynamic = payload["dynamic_packaging"]
    if dynamic.get("mode") != "structured_v1":
        raise ValueError("structured dynamic packaging is required for formal rendering")
    variants = payload.get("variants")
    if not isinstance(variants, list) or not variants:
        raise ValueError("formal packaging has no verified variants")
    assignments = payload.get("caption_motion", {}).get("assignments")
    variant_ids = [
        item.get("variant_id") if isinstance(item, dict) else None
        for item in variants
    ]
    assignment_ids = [
        item.get("variant_id") if isinstance(item, dict) else None
        for item in assignments
    ] if isinstance(assignments, list) else []
    if (
        len(assignment_ids) != len(variant_ids)
        or len(assignment_ids) != len(set(assignment_ids))
        or set(assignment_ids) != set(variant_ids)
    ):
        raise ValueError("formal caption assignment identities mismatch")
    if job_dir is None:
        raise ValueError("formal packaging evidence root is required")
    if payload.get("packaging_plan_sha256") != packaging_plan_sha256(payload):
        raise ValueError("formal packaging plan hash mismatch")
    root = Path(job_dir).resolve()
    job = _load_object(_formal_job_file(root, "job.json", "job.json", "job"), "formal job")
    job_canvas, job_fps = _formal_job_canvas_fps(job)
    batch = _load_object(
        _formal_job_file(
            root, "artifacts/06_edit/batch_manifest.json",
            "artifacts/06_edit/batch_manifest.json", "edit batch",
        ),
        "formal edit batch",
    )
    template_relative = job.get("templates", {}).get("packaging")
    template = _load_object(
        _formal_job_file(
            root, template_relative, template_relative, "packaging template",
        ),
        "formal packaging template",
    )
    style_relative = "templates/visual-style.json"
    style = _load_object(
        _formal_job_file(root, style_relative, style_relative, "visual style"),
        "formal visual style",
    )
    edit_relative = batch.get("edit_decisions", {}).get("path")
    edit_path = _formal_job_file(
        root, edit_relative, "artifacts/06_edit/edit_decisions.json", "edit decisions",
    )
    edit = _load_object(edit_path, "formal edit decisions")
    asset_relative = "artifacts/05_assets_audio/asset_manifest.json"
    asset_manifest = _load_object(
        _formal_job_file(root, asset_relative, asset_relative, "asset manifest"),
        "formal asset manifest",
    )
    input_refs = payload.get("input_refs")
    expected_refs = [
        {"ref_type": "artifact", "ref_id": "edit_decisions", "revision": edit.get("revision")},
        {"ref_type": "artifact", "ref_id": "asset_manifest", "revision": asset_manifest.get("revision")},
        {"ref_type": "template", "ref_id": template_relative},
        {"ref_type": "template", "ref_id": style_relative},
    ]
    batch_variant_ids = batch.get("variants")
    if (
        payload.get("job_id") != job.get("job_id")
        or payload.get("run_id") != batch.get("run_id")
        or not isinstance(input_refs, list) or input_refs != expected_refs
        or edit.get("job_id") != job.get("job_id")
        or batch.get("job_id") != job.get("job_id")
        or not isinstance(batch_variant_ids, list)
        or len(batch_variant_ids) != len(set(batch_variant_ids))
        or variant_ids != batch_variant_ids
        or batch.get("edit_decisions", {}).get("sha256") != sha256_file(edit_path)
        or asset_manifest.get("job_id") != job.get("job_id")
        or payload.get("source_batch_sha256") != sha256_file(root / "artifacts/06_edit/batch_manifest.json")
        or payload.get("template_sha256") != sha256_file(root / template_relative)
        or payload.get("style_sha256") != sha256_file(root / style_relative)
        or payload.get("preset") != {
            key: template.get(key) for key in ("preset_id", "revision", "parameters")
        }
        or payload.get("visual_style") != {
            "preset_id": style.get("preset_id"), "revision": style.get("revision"),
        }
        or payload.get("caption_motion", {}).get("catalog_sha256") != sha256_file(CATALOG_PATH)
        or payload.get("caption_motion", {}).get("word_timings_sha256")
        != sha256_file(root / "artifacts/05_assets_audio/word_timings.json")
        or payload.get("selected_variant_id")
        != job.get("extensions", {}).get("selected_variant_id", batch_variant_ids[0])
    ):
        raise ValueError("formal packaging bound inputs mismatch")
    expected_dynamic = build_structured_dynamic_packaging(root, job, batch)
    expected_dynamic["state"] = dynamic["state"]
    if dynamic != expected_dynamic:
        raise ValueError("formal dynamic packaging hash, identity, or decision mismatch")
    if isinstance(transition, dict):
        expected_transition = build_structured_transition_motion(root, job, batch)
        expected_transition["state"] = transition["state"]
        if transition != expected_transition:
            raise ValueError("formal transition hash, identity, or decision mismatch")
    sfx = payload.get("sfx_packaging")
    try:
        expected_sfx = plan_sfx_packaging(root, job, payload, sfx["seed"])
        expected_sfx["state"] = sfx["state"]
    except (KeyError, TypeError, ValueError):
        raise ValueError("formal SFX packaging mismatch") from None
    if sfx != expected_sfx:
        raise ValueError("formal SFX packaging mismatch")
    runtimes = job.get("runtimes")
    if not isinstance(runtimes, dict):
        raise ValueError("formal runtime evidence mismatch")
    runtime = hyperframes_runtime_identity(runtimes.get("hyperframes"))
    verification_schema = _load_object(
        Path(__file__).parents[1] / "schemas" / "hyperframes-verification.schema.json",
        "HyperFrames verification schema",
    )
    asset_manifest_path = _formal_job_file(root, "artifacts/05_assets_audio/asset_manifest.json", "artifacts/05_assets_audio/asset_manifest.json", "asset manifest")
    asset_manifest = _load_object(asset_manifest_path, "formal asset manifest")
    word_path = _formal_word_asset(asset_manifest, payload.get("caption_motion", {}), root)
    selected_variant_id = payload.get("selected_variant_id")
    if selected_variant_id not in {item.get("variant_id") for item in variants if isinstance(item, dict)}:
        raise ValueError("formal selected variant identity mismatch")
    _, dynamic_copies, _, dynamic_hashes = _formal_dynamic_inputs(
        root, dynamic, selected_variant_id,
    )
    source_manifest_path = _formal_job_file(
        root, "inputs/manifest.json", "inputs/manifest.json", "source manifest",
    )
    source_manifest = _load_object(source_manifest_path, "formal source manifest")
    common = {
        "packaging_plan": payload["packaging_plan_sha256"],
        "timings": sha256_file(_formal_job_file(root, "artifacts/05_assets_audio/timings.json", "artifacts/05_assets_audio/timings.json", "timings")),
        "word_timings": sha256_file(word_path),
        "catalog": sha256_file(CATALOG_PATH),
        "asset_manifest": sha256_file(asset_manifest_path),
        "source_manifest": sha256_file(source_manifest_path),
        "visual_style": sha256_file(_formal_job_file(root, "templates/visual-style.json", "templates/visual-style.json", "visual style")),
        **dynamic_hashes,
    }
    verified_count = 0
    for variant in variants:
        reference = variant.get("hyperframes") if isinstance(variant, dict) else None
        if variant.get("variant_id") != selected_variant_id:
            if reference is not None:
                raise ValueError("unselected variant must not be packaged")
            continue
        if not isinstance(reference, dict) or reference.get("status") != "portable_verified":
            raise ValueError("formal variant is not portable_verified")
        verified_count += 1
        variant_id = variant.get("variant_id")
        if not isinstance(variant_id, str) or _SAFE_TOKEN.fullmatch(variant_id) is None:
            raise ValueError("formal variant identity mismatch")
        timeline_relative = f"renders/variants/{variant_id}/timeline.json"
        has_selected_sfx = any(
            item.get("variant_id") == variant_id and item.get("state") == "selected"
            for item in payload.get("sfx_packaging", {}).get("decisions", [])
            if isinstance(item, dict)
        )
        base_relative = f"renders/variants/{variant_id}/{'sfx-preview' if has_selected_sfx else 'preview'}.mp4"
        packaged_relative = f"renders/variants/{variant_id}/hyperframes/preview.mp4"
        verification_relative = f"renders/variants/{variant_id}/hyperframes/verification.json"
        timeline = _formal_job_file(root, variant.get("timeline_path"), timeline_relative, "timeline")
        base_preview = _formal_job_file(
            root, base_relative if has_selected_sfx else variant.get("preview_path"),
            base_relative, "base preview",
        )
        packaged_preview = _formal_job_file(root, reference.get("preview_path"), packaged_relative, "preview")
        verification_path = _formal_job_file(root, reference.get("verification_path"), verification_relative, "verification")
        if variant.get("timeline_sha256") != sha256_file(timeline):
            raise ValueError("formal timeline hash mismatch")
        timeline_payload = _load_object(timeline, "formal timeline")
        expected_width, expected_height, expected_duration_us, expected_fps = _formal_timeline(
            timeline_payload, job_canvas, job_fps,
        )
        if reference.get("preview_sha256") != sha256_file(packaged_preview):
            raise ValueError("formal preview hash mismatch")
        if reference.get("verification_sha256") != sha256_file(verification_path):
            raise ValueError("formal verification hash mismatch")
        verification = _fresh_report(verification_path.parent)
        transition_copies, transition_hashes = {}, {}
        if "transition_motion" in formal_layers:
            _, transition_copies, _, transition_hashes = _formal_transition_inputs(
                root, transition, timeline_payload, variant_id, source_manifest,
            )
        expected_inputs = {
            **common,
            **transition_hashes,
            "timeline": sha256_file(timeline),
            "base_preview": sha256_file(base_preview),
            "assignment": hashlib.sha256(json.dumps(
                next(item for item in assignments if item["variant_id"] == variant_id),
                ensure_ascii=False, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest(),
        }
        expected_asset_hashes = {
            f"{sha256_file(source)}{source.suffix.lower()}": sha256_file(source)
            for source in [
                base_preview, *dynamic_copies.values(), *transition_copies.values(),
            ]
        }
        if not schema_matches(verification, verification_schema):
            raise ValueError("formal verification schema mismatch")
        if verification.get("input_sha256") != expected_inputs:
            raise ValueError("formal verification input refs mismatch")
        commands = verification.get("commands")
        expected_at = ",".join(f"{value / 1000:.3f}" for value in verification.get("keyframe_ms", []))
        inspection = verification.get("keyframe_inspection")
        expected_command_argv = [
            [runtime["resolved_path"], "lint", "--json"],
            [runtime["resolved_path"], "check"],
            [runtime["resolved_path"], "inspect", "--json", "--at", expected_at, "--timeout", "30000"],
        ]
        render_argv = commands[3].get("argv") if isinstance(commands, list) and len(commands) == 4 else None
        render_output = (
            Path(render_argv[3])
            if isinstance(render_argv, list) and len(render_argv) == 10
            and render_argv[:3] == [runtime["resolved_path"], "render", "--output"]
            else None
        )
        render_argv_matches = (
            render_output is not None
            and render_output.parent == Path(".")
            and render_output.name.startswith(".preview.")
            and render_output.suffix == ".mp4"
            and render_argv == [
                runtime["resolved_path"], "render", "--output", render_output.name,
                "--fps", str(expected_fps), "--quality", "standard",
                "--workers", "1",
            ]
        )
        if (
            not isinstance(commands, list)
            or [item.get("phase") if isinstance(item, dict) else None for item in commands]
            != ["lint", "check", "inspect", "render"]
            or any(item.get("returncode") != 0 for item in commands)
            or verification.get("runtime") != runtime
            or [item.get("argv") for item in commands[:3]] != expected_command_argv
            or not render_argv_matches
            or not isinstance(inspection, dict)
            or inspection.get("requested_ms") != verification.get("keyframe_ms")
            or inspection.get("sample_seconds") != [value / 1000 for value in verification.get("keyframe_ms", [])]
            or {inspection.get("error_count"), inspection.get("warning_count"), inspection.get("issue_count")} != {0}
        ):
            raise ValueError("formal verification runtime or commands mismatch")
        if (
            verification.get("status") != "portable_verified"
            or verification.get("layers") != formal_layers
            or verification.get("rendered_layers") != formal_layers
            or verification.get("canvas") != {
                "width": expected_width, "height": expected_height,
            }
            or verification.get("duration_us") != expected_duration_us
            or verification.get("fps") != expected_fps
            or verification.get("preset") != payload.get("preset")
            or verification.get("asset_sha256") != expected_asset_hashes
            or verification.get("capabilities") != {layer: "portable_verified" for layer in formal_layers}
            or not isinstance(verification.get("render"), dict)
            or verification["render"].get("path") != "preview.mp4"
            or verification["render"].get("sha256") != sha256_file(packaged_preview)
        ):
            raise ValueError("formal verification evidence mismatch")
    return {"status": "portable_verified", "layers": list(formal_layers), "variant_count": verified_count}


def _command_record(argv: list[str], result) -> dict:
    record = {
        "argv": argv,
        "returncode": result.returncode,
        "stdout": result.stdout if isinstance(result.stdout, str) else "",
        "stderr": result.stderr if isinstance(result.stderr, str) else "",
    }
    try:
        record["json"] = json.loads(result.stdout)
    except (TypeError, json.JSONDecodeError):
        pass
    return record


def _fresh_report(output_dir: Path) -> dict:
    report = _load_object(output_dir / "verification.json", "HyperFrames verification")
    artifacts = report.get("artifacts")
    if not isinstance(artifacts, dict) or not all(isinstance(value, str) for value in artifacts.values()):
        raise ValueError("missing HyperFrames generation evidence")
    try:
        checks = [
            ("index_html_sha256", "index.html"),
            ("design_sha256", "DESIGN.md"),
        ]
        if tuple(report.get("layers", ())) in _FORMAL_LAYER_SETS:
            checks.append(("caption_overrides_sha256", "caption-overrides.json"))
        for name, filename in checks:
            path = output_dir / filename
            if path.is_symlink() or not path.is_file() or artifacts.get(name) != sha256_file(path):
                if filename == "caption-overrides.json":
                    raise ValueError("stale HyperFrames caption overrides")
                raise ValueError("stale HyperFrames project output")
        if tuple(report.get("layers", ())) in _FORMAL_LAYER_SETS:
            overrides = _load_object(output_dir / "caption-overrides.json", "caption overrides")
            if overrides != {}:
                raise ValueError("stale HyperFrames caption overrides")
        expected_assets = report.get("asset_sha256", {})
        assets_dir = output_dir / "assets"
        if not isinstance(expected_assets, dict):
            raise ValueError("stale HyperFrames project output")
        for name, digest in expected_assets.items():
            if sha256_file(assets_dir / name) != digest:
                raise ValueError("stale HyperFrames project output")
    except OSError as error:
        raise ValueError("stale HyperFrames project output") from error
    return report


def hyperframes_evidence_is_fresh(output_dir: Path, packaged_path: Path) -> bool:
    """Return whether a verified preview still exactly binds to its packaged timeline."""
    try:
        output_dir, packaged_path = Path(output_dir), Path(packaged_path)
        report = _fresh_report(output_dir)
        commands = report.get("commands", [])
        phases = []
        for record, expected in zip(commands, ("lint", "check", "inspect")):
            argv = record.get("argv") if isinstance(record, dict) else None
            phases.append(expected if isinstance(argv, list) and expected in argv else None)
        return (
            report.get("status") == "verified"
            and report.get("timeline_sha256") == sha256_file(packaged_path)
            and [record.get("returncode") for record in commands] == [0, 0, 0]
            and phases == ["lint", "check", "inspect"]
        )
    except (KeyError, OSError, ValueError, TypeError, json.JSONDecodeError):
        return False


def verify_hyperframes_project(
    output_dir: Path,
    command: tuple[str, ...] = ("npx", "hyperframes"),
    *,
    render_output: Path = None,
    expected_duration_us: int = None,
    canvas: dict = None,
    fps: int = None,
) -> dict:
    output_dir = Path(output_dir)
    if (
        not output_dir.is_dir()
        or not isinstance(command, tuple)
        or not command
        or not all(isinstance(item, str) and item for item in command)
    ):
        raise ValueError("invalid HyperFrames verification command")
    report = _fresh_report(output_dir)
    records = []
    commands = [
        ("lint", ("lint", "--json")),
        ("check", ("check",)),
        ("inspect", ("inspect", "--json", "--samples", "15", "--timeout", "30000")),
    ]
    partial = None
    if render_output is not None:
        render_output = Path(render_output)
        rendered_layers = tuple(report.get("rendered_layers", ()))
        allowed_output = (
            output_dir.parent / "caption-preview.mp4"
            if rendered_layers == ("caption_motion",)
            else output_dir / "preview.mp4"
        ).resolve()
        if (
            render_output.resolve() != allowed_output
            or render_output.suffix.lower() != ".mp4"
            or render_output.is_symlink()
            or not isinstance(expected_duration_us, int)
            or isinstance(expected_duration_us, bool)
            or expected_duration_us <= 0
            or not isinstance(canvas, dict)
            or set(canvas) != {"width", "height"}
            or not isinstance(fps, int)
            or isinstance(fps, bool)
            or fps <= 0
        ):
            raise ValueError("invalid formal HyperFrames render request")
        if (
            tuple(report.get("layers", ())) not in _FORMAL_LAYER_SETS
            or report.get("layers") != report.get("rendered_layers")
            or report.get("canvas") != canvas or report.get("fps") != fps
            or report.get("duration_us") != expected_duration_us
        ):
            raise ValueError("formal HyperFrames project contract mismatch")
        safe = report.get("safe_area")
        keyframes = report.get("keyframe_ms")
        if (
            not isinstance(safe, dict)
            or set(safe) != {"top", "right", "bottom", "left"}
            or safe["left"] + safe["right"] >= canvas["width"]
            or safe["top"] + safe["bottom"] >= canvas["height"]
            or not isinstance(keyframes, list)
            or not keyframes
            or any(not isinstance(value, int) or value < 0 or value > expected_duration_us // 1000 for value in keyframes)
        ):
            raise ValueError("formal HyperFrames safe area or keyframes invalid")
        at = ",".join(f"{value / 1000:.3f}" for value in keyframes)
        commands[2] = ("inspect", ("inspect", "--json", "--at", at, "--timeout", "30000"))
        try:
            runtime = hyperframes_runtime_identity(command[0])
        except ValueError as error:
            report.update({"status": "failed", "failed_phase": "runtime", "commands": []})
            atomic_write_json(output_dir / "verification.json", report)
            raise HyperFramesVerificationError(str(error), report) from error
        report["runtime"] = runtime
        command = (runtime["resolved_path"], *command[1:])
        descriptor, name = tempfile.mkstemp(prefix=".preview.", suffix=".mp4", dir=output_dir)
        os.close(descriptor)
        partial = Path(name)
        partial.unlink()
        commands.append((
            "render", (
                "render", "--output", partial.name, "--fps", str(fps),
                "--quality", "standard", "--workers", "1",
            ),
        ))
    for phase, extra in commands:
        argv = [*command, *extra]
        try:
            result = subprocess.run(
                argv,
                cwd=output_dir,
                timeout=900 if phase == "render" else 120,
                capture_output=True,
                text=True,
                check=False,
                shell=False,
            )
            record = _command_record(argv, result)
        except (OSError, subprocess.TimeoutExpired) as error:
            record = {"argv": argv, "returncode": None, "stdout": "", "stderr": str(error)}
        record["phase"] = phase
        records.append(record)
        parsed = record.get("json")
        console_errors = []
        if isinstance(parsed, dict):
            for key in ("errors", "consoleErrors", "console_errors"):
                value = parsed.get(key)
                if isinstance(value, list):
                    console_errors.extend(value)
        if render_output is not None and phase == "inspect":
            expected_seconds = [value / 1000 for value in report["keyframe_ms"]]
            samples = parsed.get("samples") if isinstance(parsed, dict) else None
            actual_seconds = []
            if isinstance(samples, list):
                for sample in samples:
                    value = sample.get("time") if isinstance(sample, dict) else sample
                    if not isinstance(value, (int, float)) or isinstance(value, bool):
                        actual_seconds = []
                        break
                    actual_seconds.append(float(value))
            inspection_counts = {
                "error_count": parsed.get("errorCount") if isinstance(parsed, dict) else None,
                "warning_count": parsed.get("warningCount") if isinstance(parsed, dict) else None,
                "issue_count": parsed.get("issueCount") if isinstance(parsed, dict) else None,
            }
            if (
                not isinstance(parsed, dict)
                or parsed.get("ok") is not True
                or inspection_counts != {"error_count": 0, "warning_count": 0, "issue_count": 0}
                or len(actual_seconds) != len(expected_seconds)
                or any(abs(actual - expected) > 0.0005 for actual, expected in zip(actual_seconds, expected_seconds))
            ):
                console_errors.append("incomplete or non-zero keyframe inspection")
            else:
                report["keyframe_inspection"] = {
                    "requested_ms": list(report["keyframe_ms"]),
                    "sample_seconds": actual_seconds,
                    **inspection_counts,
                }
        if render_output is not None:
            record.pop("json", None)
        if record["returncode"] != 0 or console_errors:
            report.update({
                "status": "failed",
                "failed_phase": phase,
                "commands": records,
            })
            atomic_write_json(output_dir / "verification.json", report)
            if partial is not None:
                partial.unlink(missing_ok=True)
            raise HyperFramesVerificationError(f"HyperFrames {phase} failed", report)
    if render_output is None:
        report.update({"status": "verified", "commands": records})
    else:
        if partial is None or not partial.is_file():
            report.update({"status": "failed", "failed_phase": "render", "commands": records})
            atomic_write_json(output_dir / "verification.json", report)
            raise ValueError("HyperFrames render failed")
        from .render import inspect_loudness, inspect_media
        try:
            media = inspect_media(partial, expected_duration_us=expected_duration_us, canvas=canvas)
            media.update(inspect_loudness(partial))
        except Exception:
            partial.unlink(missing_ok=True)
            report.update({"status": "failed", "failed_phase": "render_media", "commands": records})
            atomic_write_json(output_dir / "verification.json", report)
            raise
        partial.replace(render_output)
        media["path"] = render_output.name
        media["sha256"] = sha256_file(render_output)
        report.update({
            "status": "portable_verified",
            "commands": records,
            "capabilities": {layer: "portable_verified" for layer in report["rendered_layers"]},
            "render": media,
        })
    report.pop("failed_phase", None)
    atomic_write_json(output_dir / "verification.json", report)
    return report
