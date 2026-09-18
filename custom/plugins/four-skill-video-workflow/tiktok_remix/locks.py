"""Immutable production locks for the four-page friendly workflow."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from .framework import schema_matches
from .io import atomic_write_json


LOCK_TYPES = ("content", "audio", "packaging", "delivery")
_ORDER = {name: index for index, name in enumerate(LOCK_TYPES)}
_IMPACT = {
    "product": 0, "claims": 0, "script": 0, "shots": 0,
    "voice": 1, "music": 1, "sfx": 1,
    "caption_style": 2, "sticker": 2, "effect": 2, "transition": 2,
    "delivery": 3,
}
_SHA = set("0123456789abcdef")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _payload_sha256(payload: dict) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _is_sha(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= _SHA


def _job_file(job_dir: Path, relative: object) -> Path:
    if not isinstance(relative, str) or not relative or relative.startswith("/") or "\\" in relative:
        raise ValueError("invalid lock asset path")
    if any(part in {"", ".", ".."} for part in relative.split("/")):
        raise ValueError("invalid lock asset path")
    root = Path(job_dir).resolve()
    path = root.joinpath(*relative.split("/")).resolve()
    if os.path.commonpath((str(root), str(path))) != str(root):
        raise ValueError("lock asset escapes job")
    return path


def _asset(job_dir: Path, value: object) -> None:
    if not isinstance(value, dict) or set(value) != {"path", "sha256"}:
        raise ValueError("invalid lock asset")
    path = _job_file(job_dir, value["path"])
    if path.is_symlink() or not path.is_file() or not _is_sha(value["sha256"]):
        raise ValueError("invalid lock asset")
    if _sha256(path) != value["sha256"]:
        raise ValueError("lock asset hash mismatch")


def _lock_path(job_dir: Path, lock_type: str) -> Path:
    return Path(job_dir).resolve() / "state" / "locks" / f"{lock_type}.json"


def _lock_sha(job_dir: Path, lock_type: str) -> str:
    path = _lock_path(job_dir, lock_type)
    if not path.is_file():
        raise ValueError(f"missing {lock_type} lock")
    return _sha256(path)


def _approval(payload: dict) -> None:
    value = payload.get("approval_ref")
    if not isinstance(value, str) or not value.startswith("approval_"):
        raise ValueError("invalid lock approval")


def _validate_content(job_dir: Path, payload: dict) -> None:
    _approval(payload)
    sources = payload.get("sources")
    required = {
        "product_facts", "claim_policy", "selection", "script",
        "scene_plan", "creative_intent",
    }
    if not isinstance(sources, dict) or set(sources) != required:
        raise ValueError("content lock requires all sources")
    for value in sources.values():
        _asset(job_dir, value)


def _validate_audio(job_dir: Path, payload: dict) -> None:
    _approval(payload)
    if payload.get("content_lock_sha256") != _lock_sha(job_dir, "content"):
        raise ValueError("audio lock content hash mismatch")
    voices = payload.get("voices")
    if not isinstance(voices, list) or len(voices) != 3:
        raise ValueError("audio lock requires exactly three voices")
    voice_ids = []
    for voice in voices:
        if not isinstance(voice, dict) or voice.get("qa_status") != "passed":
            raise ValueError("voice QA did not pass")
        voice_ids.append(voice.get("voice_id"))
        _asset(job_dir, {"path": voice.get("file"), "sha256": voice.get("sha256")})
        _asset(job_dir, {
            "path": voice.get("word_timings_file"),
            "sha256": voice.get("word_timings_sha256"),
        })
    if len(set(voice_ids)) != 3 or payload.get("approved_voice_id") not in voice_ids:
        raise ValueError("invalid approved voice")
    music = payload.get("music")
    if not isinstance(music, dict):
        raise ValueError("audio lock requires licensed BGM")
    if music.get("mode") == "voice_only":
        if music.get("explicitly_approved") is not True:
            raise ValueError("voice-only delivery requires explicit approval")
    else:
        if music.get("mode") != "licensed_bgm" or music.get("license_status") != "commercial_use_confirmed":
            raise ValueError("audio lock requires licensed BGM")
        _asset(job_dir, {"path": music.get("path"), "sha256": music.get("sha256")})
    sfx = payload.get("sfx")
    if not isinstance(sfx, list) or not sfx:
        raise ValueError("audio lock requires real licensed SFX")
    for item in sfx:
        if (
            not isinstance(item, dict)
            or item.get("kind") == "placeholder_silence"
            or item.get("license_status") != "commercial_use_confirmed"
        ):
            raise ValueError("audio lock requires real licensed SFX")
        _asset(job_dir, {"path": item.get("path"), "sha256": item.get("sha256")})


def _validate_packaging(job_dir: Path, payload: dict) -> None:
    _approval(payload)
    if payload.get("audio_lock_sha256") != _lock_sha(job_dir, "audio"):
        raise ValueError("packaging lock audio hash mismatch")
    _asset(job_dir, payload.get("edit_decisions"))
    operations = payload.get("operations")
    if not isinstance(operations, dict):
        raise ValueError("packaging lock operations are required")
    for kind in ("caption", "sticker", "effect", "transition", "sfx", "bgm"):
        items = operations.get(kind)
        if not isinstance(items, list) or not items:
            raise ValueError(f"packaging lock requires {kind} operations")
        for item in items:
            if not isinstance(item, dict) or not all(
                isinstance(item.get(key), int) and not isinstance(item.get(key), bool)
                for key in ("start_us", "end_us")
            ) or item["start_us"] < 0 or item["end_us"] <= item["start_us"]:
                raise ValueError(f"invalid {kind} operation")
    for kind in ("sfx", "bgm"):
        for item in operations[kind]:
            if (
                item.get("asset_id") == "sfx_placeholder"
                or not _is_sha(item.get("asset_sha256"))
                or item.get("license_status") != "commercial_use_confirmed"
            ):
                raise ValueError(f"packaging lock requires licensed {kind} operations")


def _validate_delivery(job_dir: Path, payload: dict) -> None:
    _approval(payload)
    if payload.get("packaging_lock_sha256") != _lock_sha(job_dir, "packaging"):
        raise ValueError("delivery lock packaging hash mismatch")
    _asset(job_dir, payload.get("final_video"))
    _asset(job_dir, payload.get("delivery_manifest"))
    native = payload.get("native_editor")
    if not isinstance(native, dict) or native.get("status") not in {"not_run", "passed"}:
        raise ValueError("invalid native editor status")


_VALIDATORS = {
    "content": _validate_content,
    "audio": _validate_audio,
    "packaging": _validate_packaging,
    "delivery": _validate_delivery,
}


def publish_lock(job_dir: Path, lock_type: str, payload: dict) -> Path:
    """Validate and atomically publish one immutable lock."""
    if lock_type not in LOCK_TYPES or not isinstance(payload, dict):
        raise ValueError("invalid lock")
    _VALIDATORS[lock_type](Path(job_dir), payload)
    envelope = {
        "schema_version": "1.0.0",
        "lock_id": f"{lock_type}_lock",
        "lock_type": lock_type,
        "revision": 1,
        "payload_sha256": _payload_sha256(payload),
        "payload": payload,
    }
    schema_path = Path(__file__).parents[1] / "schemas" / "production-lock.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    if not schema_matches(envelope, schema):
        raise ValueError("production lock schema validation failed")
    path = _lock_path(job_dir, lock_type)
    if path.exists():
        current = json.loads(path.read_text(encoding="utf-8"))
        if current == envelope:
            return path
        raise ValueError(f"{lock_type} lock is immutable")
    atomic_write_json(path, envelope)
    return path


def affected_locks(changes: set[str]) -> tuple[str, ...]:
    """Return only downstream locks invalidated by the named change kinds."""
    indexes = [_IMPACT[name] for name in changes if name in _IMPACT]
    return () if not indexes else LOCK_TYPES[min(indexes):]


def invalidate_locks(job_dir: Path, changes: set[str]) -> dict:
    """Archive affected locks so their replacements can be published."""
    job = Path(job_dir).resolve()
    affected = affected_locks(changes)
    history = job / "state" / "lock-history"
    moved = []
    for lock_type in reversed(affected):
        current = _lock_path(job, lock_type)
        if not current.is_file():
            continue
        history.mkdir(parents=True, exist_ok=True)
        archived = history / f"{lock_type}-{_sha256(current)}.json"
        if archived.exists():
            current.unlink()
        else:
            current.replace(archived)
        moved.append(lock_type)
    return {"invalidated": [name for name in affected if name in moved]}


def validate_lock_chain(job_dir: Path) -> list[str]:
    """Revalidate published locks and their current upstream hashes."""
    errors = []
    for lock_type in LOCK_TYPES:
        path = _lock_path(job_dir, lock_type)
        if not path.exists():
            continue
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
            payload = envelope["payload"]
            if (
                envelope.get("lock_type") != lock_type
                or envelope.get("payload_sha256") != _payload_sha256(payload)
            ):
                raise ValueError("lock envelope hash mismatch")
            _VALIDATORS[lock_type](Path(job_dir), payload)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
            errors.append(f"{lock_type}: {error}")
    return errors
