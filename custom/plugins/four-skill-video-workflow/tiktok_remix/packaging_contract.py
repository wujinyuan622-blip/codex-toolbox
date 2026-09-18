import json
import math
import re
from datetime import datetime
from pathlib import Path

from tiktok_remix.io import atomic_write_json


PORTABLE_CAPABILITIES = frozenset({
    "text.basic",
    "caption.basic_style",
    "sticker.image",
    "keyframe.transform",
    "speed.constant",
    "transition.crossfade",
    "effect.video_preset",
    "audio.fade",
})

EDITOR_STATUSES = frozenset({
    "unknown", "unsupported", "implemented_unverified", "verified_native",
})
PREVIEW_STATUSES = frozenset({
    "unknown", "unsupported", "preview_supported_approx", "preview_supported",
})
_CAPABILITY_REGISTRY_KEYS = {"version", "targets"}
_CAPABILITY_TARGET_KEYS = {
    "profile_id", "app", "adapter", "template_sha256", "environment",
    "capabilities", "native_mappings", "evidence_hashes", "verified_at",
}
_CAPABILITY_TARGETS = ("hyperframes", "capcut", "jianying")
_CAPABILITY_PROFILE_IDS = {
    "hyperframes": "hyperframes-0.1.2",
    "capcut": "macos-capcut-9.1",
    "jianying": "windows-jianying-runtime-profile",
}
_ISO_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_UNVERIFIED_VERSIONS = {"unknown", "unavailable", "runtime-supplied"}

PORTABLE_OPERATION_KINDS = {
    "text": "text.basic",
    "caption": "caption.basic_style",
    "image": "sticker.image",
    "keyframe": "keyframe.transform",
    "speed": "speed.constant",
    "transition": "transition.crossfade",
    "effect": "effect.video_preset",
    "audio-fade": "audio.fade",
}

_SHA256 = re.compile(r"[0-9a-f]{64}")
_PACKAGING_KEYS = {"version", "template_id", "operations"}
_STYLE_KEYS = {"version", "style_id", "colors", "font_family", "safe_area"}
_V1_TIMELINE_KEYS = {
    "version", "video_id", "seed", "template_id", "input_fingerprint", "canvas",
    "duration_us", "tracks", "selection_signature", "similarity",
}
_V2_TIMELINE_KEYS = {
    "version", "video_id", "parent_timeline_sha256", "required_capabilities",
    "tracks", "transitions", "effects",
}
_TIMELINE_KEYS = _V1_TIMELINE_KEYS | _V2_TIMELINE_KEYS
_SEGMENT_KEYS = {
    "segment_id", "asset_kind", "asset_path", "text", "source_range",
    "timeline_range", "volume", "opacity", "speed", "style_preset",
    "transform", "keyframes", "provenance",
}
_KEYFRAME_PROPERTIES = {
    "x", "y", "scale_x", "scale_y", "rotation_deg", "opacity", "volume",
}


def _object(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid JSON: {path}") from error
    if not isinstance(payload, dict):
        raise ValueError(f"expected object: {path}")
    return payload


def _validate_capability_registry(registry: dict) -> None:
    if not isinstance(registry, dict) or set(registry) != _CAPABILITY_REGISTRY_KEYS:
        raise ValueError("invalid capability registry")
    if registry["version"] != "1.0" or not isinstance(registry["targets"], dict):
        raise ValueError("invalid capability registry")
    if set(registry["targets"]) != set(_CAPABILITY_TARGETS):
        raise ValueError("invalid capability registry")
    for name in _CAPABILITY_TARGETS:
        target = registry["targets"][name]
        if (
            not isinstance(target, dict)
            or set(target) != _CAPABILITY_TARGET_KEYS
            or target["profile_id"] != _CAPABILITY_PROFILE_IDS[name]
            or not _versioned_name(target["app"])
            or not _versioned_name(target["adapter"])
            or not isinstance(target["template_sha256"], str)
            or _SHA256.fullmatch(target["template_sha256"]) is None
            or not _environment(target["environment"])
            or not isinstance(target["capabilities"], dict)
            or set(target["capabilities"]) != PORTABLE_CAPABILITIES
            or not _native_mappings(target["native_mappings"])
            or not _evidence_hashes(target["evidence_hashes"])
            or not _utc_timestamp(target["verified_at"])
        ):
            raise ValueError("invalid capability registry")
        statuses = PREVIEW_STATUSES if name == "hyperframes" else EDITOR_STATUSES
        if not all(status in statuses for status in target["capabilities"].values()):
            raise ValueError("invalid capability registry")
        if (
            name != "hyperframes"
            and "verified_native" in target["capabilities"].values()
            and (
                target["app"]["version"] in _UNVERIFIED_VERSIONS
                or target["adapter"]["version"] in _UNVERIFIED_VERSIONS
            )
        ):
            raise ValueError("invalid capability registry")


def _versioned_name(value) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == {"name", "version"}
        and all(_nonempty_string(item) for item in value.values())
    )


def _utc_timestamp(value) -> bool:
    if not isinstance(value, str) or _ISO_TIMESTAMP.fullmatch(value) is None:
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def _environment(value) -> bool:
    return (
        isinstance(value, dict)
        and bool(value)
        and all(_nonempty_string(key) and _nonempty_string(item) for key, item in value.items())
    )


def _native_mappings(value) -> bool:
    return (
        isinstance(value, dict)
        and all(
            _portable_capability(capability)
            and isinstance(mapping, dict)
            and not _contains_wildcard(mapping)
            for capability, mapping in value.items()
        )
    )


def _contains_wildcard(value) -> bool:
    if isinstance(value, dict):
        return any(key == "*" or _contains_wildcard(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_contains_wildcard(item) for item in value)
    return value == "*"


def _evidence_hashes(value) -> bool:
    return (
        isinstance(value, dict)
        and bool(value)
        and all(_nonempty_string(name) and isinstance(digest, str) and _SHA256.fullmatch(digest) for name, digest in value.items())
    )


def load_capability_registry(path: Path) -> dict:
    registry = _object(path)
    _validate_capability_registry(registry)
    return registry


def resolve_compatibility(required: list[str], registry: dict) -> dict:
    if not isinstance(required, list) or not all(_portable_capability(item) for item in required):
        raise ValueError("invalid portable capability")
    _validate_capability_registry(registry)
    targets = registry["targets"]
    failures = []
    for operation in sorted(set(required)):
        preview = targets["hyperframes"]["capabilities"][operation]
        if preview not in {"preview_supported", "preview_supported_approx"}:
            failures.append({
                "operation": operation,
                "target": "hyperframes",
                "status": preview,
            })
        for target in ("capcut", "jianying"):
            status = targets[target]["capabilities"][operation]
            if status != "verified_native":
                failures.append({
                    "operation": operation,
                    "target": target,
                    "status": status,
                })
    return {
        "status": "passed" if not failures else "blocked",
        "required": sorted(set(required)),
        "profiles": {
            name: targets[name]["profile_id"]
            for name in _CAPABILITY_TARGETS
        },
        "unsupported": failures,
    }


def write_compatibility(version_dir: Path, report: dict) -> Path:
    path = Path(version_dir) / "compatibility.json"
    atomic_write_json(path, report)
    return path


def _number(value, *, minimum=None, maximum=None, positive=False) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and (minimum is None or value >= minimum)
        and (maximum is None or value <= maximum)
        and (not positive or value > 0)
    )


def _nonempty_string(value) -> bool:
    return isinstance(value, str) and bool(value)


def _time_range(value) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == {"start_us", "end_us"}
        and all(isinstance(value[item], int) and not isinstance(value[item], bool) for item in value)
        and value["start_us"] >= 0
        and value["end_us"] > value["start_us"]
    )


def _safe_relative_asset_path(value) -> bool:
    if not _nonempty_string(value) or "\\" in value:
        return False
    path = Path(value)
    return not path.is_absolute() and ".." not in path.parts and path.parts != (".",)


def _editor_specific_string(value) -> bool:
    return isinstance(value, str) and ("capcut" in value.lower() or "jianying" in value.lower())


def _contains_editor_specific_reference(value) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                key_lower = key.lower()
                if (
                    "capcut" in key_lower
                    or "jianying" in key_lower
                    or key_lower.startswith("editor_")
                    or (
                        key_lower.endswith(("_id", "_path"))
                        or key_lower in {"preset", "style_preset"}
                    ) and _editor_specific_string(item)
                ):
                    return True
            if _contains_editor_specific_reference(item):
                return True
        return False
    if isinstance(value, list):
        return any(_contains_editor_specific_reference(item) for item in value)
    return False


def _portable_capability(value) -> bool:
    return isinstance(value, str) and value in PORTABLE_CAPABILITIES


def _contains_unknown_capability(value) -> bool:
    if isinstance(value, dict):
        return any(
            key == "capability" and not _portable_capability(item)
            or _contains_unknown_capability(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_unknown_capability(item) for item in value)
    return False


def _validate_operation(operation) -> bool:
    if not isinstance(operation, dict):
        return False
    base = {
        "operation_id", "capability", "kind", "text",
        "start_us", "end_us", "style_preset",
    }
    targeted = operation.get("kind") in {"keyframe", "speed", "audio-fade"}
    if set(operation) != base | ({"target", "parameters"} if targeted else set()):
        return False
    if (
        not all(_nonempty_string(operation[key]) for key in ("operation_id", "kind", "style_preset"))
        or operation["kind"] not in PORTABLE_OPERATION_KINDS
        or operation["capability"] != PORTABLE_OPERATION_KINDS.get(operation["kind"])
        or not isinstance(operation["text"], str)
        or not _time_range({"start_us": operation["start_us"], "end_us": operation["end_us"]})
    ):
        return False
    if not targeted:
        return True
    target = operation["target"]
    parameters = operation["parameters"]
    if (
        not isinstance(target, dict)
        or set(target) != {"track_id", "segment_id"}
        or not all(_nonempty_string(value) for value in target.values())
        or not isinstance(parameters, dict)
    ):
        return False
    if operation["kind"] == "speed":
        return (
            set(parameters) == {"rate"}
            and _number(parameters["rate"], positive=True)
        )
    if operation["kind"] == "audio-fade":
        return (
            set(parameters) == {"fade_in_us", "fade_out_us"}
            and all(
                isinstance(parameters[name], int)
                and not isinstance(parameters[name], bool)
                and parameters[name] >= 0
                for name in parameters
            )
        )
    keyframes = parameters.get("keyframes")
    return (
        set(parameters) == {"keyframes"}
        and isinstance(keyframes, list)
        and bool(keyframes)
        and all(
            isinstance(keyframe, dict)
            and set(keyframe) == {"offset_us", "property", "value"}
            and isinstance(keyframe["offset_us"], int)
            and not isinstance(keyframe["offset_us"], bool)
            and keyframe["offset_us"] >= 0
            and keyframe["property"] in {
                "x", "y", "scale", "rotation_deg", "opacity",
            }
            and _number(keyframe["value"])
            and (
                keyframe["property"] != "opacity"
                or 0 <= keyframe["value"] <= 1
            )
            for keyframe in keyframes
        )
    )


def _validate_style(style: dict) -> bool:
    safe_area = style["safe_area"]
    return (
        style["version"] == "1.0"
        and _nonempty_string(style["style_id"])
        and _nonempty_string(style["font_family"])
        and isinstance(style["colors"], dict)
        and bool(style["colors"])
        and all(_nonempty_string(name) and isinstance(color, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", color) for name, color in style["colors"].items())
        and isinstance(safe_area, dict)
        and set(safe_area) == {"top", "right", "bottom", "left"}
        and all(isinstance(edge, int) and not isinstance(edge, bool) and edge >= 0 for edge in safe_area.values())
    )


def load_packaging_inputs(job_dir: Path) -> tuple[dict, dict]:
    templates = Path(job_dir) / "templates"
    packaging = _object(templates / "packaging.json")
    style = _object(templates / "visual-style.json")
    if (
        set(packaging) != _PACKAGING_KEYS
        or packaging["version"] != "1.0"
        or not _nonempty_string(packaging["template_id"])
        or not isinstance(packaging["operations"], list)
        or not all(_validate_operation(operation) for operation in packaging["operations"])
    ):
        raise ValueError("invalid packaging template")
    if set(style) != _STYLE_KEYS or not _validate_style(style):
        raise ValueError("invalid visual style")
    return packaging, style


def _validate_roughcut_segment(segment) -> bool:
    if not isinstance(segment, dict) or set(segment) != {
        "segment_id", "source_range", "timeline_range", "volume", "transform", "provenance",
    }:
        return False
    if not _nonempty_string(segment["segment_id"]) or not _time_range(segment["source_range"]) or not _time_range(segment["timeline_range"]) or not _number(segment["volume"], minimum=0):
        return False
    transform = segment["transform"]
    if (
        not isinstance(transform, dict)
        or set(transform) != {"x", "y", "scale_x", "scale_y", "rotation_deg"}
        or not all(_number(value) for value in transform.values())
        or transform["scale_x"] != transform["scale_y"]
    ):
        return False
    provenance = segment["provenance"]
    return (
        isinstance(provenance, dict)
        and set(provenance) in ({"source_id", "source_fingerprint"}, {"source_id", "source_fingerprint", "operation"})
        and all(_nonempty_string(provenance[key]) for key in ("source_id", "source_fingerprint"))
        and ("operation" not in provenance or isinstance(provenance["operation"], str))
    )


def _validate_segment(segment) -> None:
    if _validate_roughcut_segment(segment):
        return
    if not isinstance(segment, dict) or not {"segment_id", "asset_kind", "text", "source_range", "timeline_range", "volume", "opacity", "speed", "style_preset", "transform", "keyframes", "provenance"} <= set(segment) or not set(segment) <= _SEGMENT_KEYS:
        raise ValueError("invalid packaged segment")
    if not _nonempty_string(segment["segment_id"]) or segment["asset_kind"] not in {"video", "audio", "text", "image"} or not isinstance(segment["text"], str) or not _nonempty_string(segment["style_preset"]):
        raise ValueError("invalid packaged segment")
    if "asset_path" in segment and not _safe_relative_asset_path(segment["asset_path"]):
        raise ValueError("invalid relative asset path")
    if not _time_range(segment["source_range"]) or not _time_range(segment["timeline_range"]):
        raise ValueError("invalid segment time range")
    if not _number(segment["volume"], minimum=0) or not _number(segment["opacity"], minimum=0, maximum=1) or not _number(segment["speed"], positive=True):
        raise ValueError("invalid segment numeric value")
    transform = segment["transform"]
    if (
        not isinstance(transform, dict)
        or set(transform) != {"x", "y", "scale_x", "scale_y", "rotation_deg"}
        or not all(_number(value) for value in transform.values())
        or transform["scale_x"] != transform["scale_y"]
    ):
        raise ValueError("invalid uniform scale transform")
    provenance = segment["provenance"]
    if (
        not isinstance(provenance, dict)
        or set(provenance) not in (
            {"source_id", "source_fingerprint"},
            {"source_id", "source_fingerprint", "operation"},
        )
        or not all(_nonempty_string(value) for value in provenance.values())
    ):
        raise ValueError("invalid segment provenance")
    keyframes = segment["keyframes"]
    if not isinstance(keyframes, list):
        raise ValueError("invalid keyframes")
    offsets = []
    for keyframe in keyframes:
        if (
            not isinstance(keyframe, dict)
            or set(keyframe) != {"offset_us", "property", "value"}
            or not isinstance(keyframe["offset_us"], int)
            or isinstance(keyframe["offset_us"], bool)
            or keyframe["offset_us"] < 0
            or keyframe["property"] not in _KEYFRAME_PROPERTIES
            or not _number(keyframe["value"])
        ):
            raise ValueError("invalid keyframe")
        offsets.append(keyframe["offset_us"])
    if offsets != sorted(offsets):
        raise ValueError("unsorted keyframe offsets")


def _validate_timed_operation(operation, capability: str) -> None:
    if (
        not isinstance(operation, dict)
        or set(operation) != {"operation_id", "capability", "preset", "start_us", "end_us"}
        or not _nonempty_string(operation["operation_id"])
        or not _nonempty_string(operation["preset"])
        or not _time_range({"start_us": operation["start_us"], "end_us": operation["end_us"]})
    ):
        raise ValueError("invalid timed operation")
    if not _portable_capability(operation["capability"]):
        raise ValueError("invalid portable capability")
    if operation["capability"] != capability:
        raise ValueError("invalid timed operation capability")


def validate_packaged_timeline(payload: dict) -> None:
    if not isinstance(payload, dict):
        raise ValueError("packaged timeline must be an object")
    parent = payload.get("parent_timeline_sha256")
    if not isinstance(parent, str) or _SHA256.fullmatch(parent) is None:
        raise ValueError("invalid parent timeline sha256")
    if _contains_editor_specific_reference(payload):
        raise ValueError("editor-specific identifiers are forbidden")
    if _contains_unknown_capability(payload):
        raise ValueError("invalid portable capability")
    if not _V2_TIMELINE_KEYS <= set(payload) or not set(payload) <= _TIMELINE_KEYS:
        raise ValueError("invalid packaged timeline top-level keys")
    if payload["version"] != "2.0" or not _nonempty_string(payload["video_id"]):
        raise ValueError("invalid packaged timeline")
    if "seed" in payload and (not isinstance(payload["seed"], int) or isinstance(payload["seed"], bool)):
        raise ValueError("invalid roughcut seed")
    if "template_id" in payload and not _nonempty_string(payload["template_id"]):
        raise ValueError("invalid roughcut template")
    if "input_fingerprint" in payload and not _nonempty_string(payload["input_fingerprint"]):
        raise ValueError("invalid roughcut fingerprint")
    if "canvas" in payload:
        canvas = payload["canvas"]
        if not isinstance(canvas, dict) or set(canvas) != {"width", "height"} or not all(isinstance(value, int) and not isinstance(value, bool) and value > 0 for value in canvas.values()):
            raise ValueError("invalid roughcut canvas")
    if "duration_us" in payload and (not isinstance(payload["duration_us"], int) or isinstance(payload["duration_us"], bool) or payload["duration_us"] < 0):
        raise ValueError("invalid roughcut duration")
    if "selection_signature" in payload and not isinstance(payload["selection_signature"], str):
        raise ValueError("invalid roughcut selection signature")
    if "similarity" in payload and not _number(payload["similarity"], minimum=0, maximum=1):
        raise ValueError("invalid roughcut similarity")
    capabilities = payload["required_capabilities"]
    if not isinstance(capabilities, list) or not all(_portable_capability(item) for item in capabilities):
        raise ValueError("invalid portable capability")
    if not all(isinstance(payload[name], list) for name in ("tracks", "transitions", "effects")):
        raise ValueError("invalid packaged timeline collections")
    for track in payload["tracks"]:
        if (
            not isinstance(track, dict)
            or set(track) != {"track_id", "type", "segments"}
            or not _nonempty_string(track["track_id"])
            or track["type"] not in {"video", "voice", "music", "caption", "text", "overlay"}
            or not isinstance(track["segments"], list)
        ):
            raise ValueError("invalid packaged track")
        for segment in track["segments"]:
            _validate_segment(segment)
    for operation in payload["transitions"]:
        _validate_timed_operation(operation, "transition.crossfade")
    for operation in payload["effects"]:
        _validate_timed_operation(operation, "effect.video_preset")
