from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

from tiktok_remix.framework import job_file, regular_file, safe_relative_path, schema_matches, sha256_path


SFX_CATALOG_PATH = Path(__file__).parents[1] / "assets" / "sfx-presets" / "catalog.json"
_SCHEMA_PATH = Path(__file__).parents[3] / "schemas" / "sfx-preset-catalog.schema.json"
_FAMILIES = {"vocal", "music", "ui", "crowd"}
_SOURCE_ORDER = {
    "dynamic_packaging": 0,
    "transition_motion": 1,
    "creative_intent": 2,
    "scene_plan": 3,
}
_ASSET_IDS = {
    "sfx_vocal_pain_scream_male_0548", "sfx_vocal_sigh_male_0549",
    "sfx_vocal_comic_reaction_male_0550", "sfx_vocal_gasp_female_0552",
    "sfx_vocal_sigh_female_0553", "sfx_music_comic_transition_0541",
    "sfx_ui_bright_chime_0547", "sfx_ui_notification_chime_0554",
    "sfx_crowd_applause_cheer_0540", "sfx_music_negative_trombone_0542",
    "sfx_music_soft_keyboard_0555", "sfx_ui_electronic_notification_0556",
}


def load_sfx_catalog(source: Path | dict = SFX_CATALOG_PATH) -> dict:
    """Load the closed local SFX catalog and verify every approved source byte."""
    try:
        path = None if isinstance(source, dict) else regular_file(Path(source), "SFX catalog")
        payload = copy.deepcopy(source) if isinstance(source, dict) else json.loads(
            path.read_text(encoding="utf-8"),
        )
        assets = payload["assets"]
        asset_ids = [item["asset_id"] for item in assets]
        if len(asset_ids) != len(set(asset_ids)):
            raise ValueError("duplicate SFX asset id")
        schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
        if not schema_matches(payload, schema) or set(asset_ids) != _ASSET_IDS:
            raise ValueError("invalid SFX preset catalog")
        asset_root = (path.parent if path is not None else SFX_CATALOG_PATH.parent).resolve()
        for item in assets:
            relative = safe_relative_path(item["file"], "SFX asset path")
            if item["family"] not in _FAMILIES or relative.split("/", 1)[0] != item["family"]:
                raise ValueError("invalid SFX family")
            if (
                item["content_review_status"] != "approved"
                or item["license_status"] != "commercial_use_confirmed"
                or item["production_eligible"] is not True
            ):
                raise ValueError("SFX asset is not production eligible")
            asset = regular_file(asset_root / relative, "SFX asset")
            if sha256_path(asset) != item["sha256"]:
                raise ValueError("SFX asset hash mismatch")
    except ValueError:
        raise
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        raise ValueError("invalid SFX preset catalog") from None
    return copy.deepcopy(payload)


def _optional_json(job_dir: Path, relative: str) -> dict:
    path = job_file(job_dir, relative)
    if not path.exists():
        return {}
    try:
        payload = json.loads(regular_file(path, relative).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise ValueError(f"invalid {relative}") from None
    if not isinstance(payload, dict):
        raise ValueError(f"invalid {relative}")
    return payload


def _version_id(value: object, known: set[str], fallback: str) -> str:
    if isinstance(value, str) and value in known:
        return value
    if isinstance(value, str) and len(value) >= 4 and value[-4] == "_" and value[-3:].isdigit():
        candidate = f"version_{value[-3:]}"
        if candidate in known:
            return candidate
    return fallback


def collect_sfx_events(job_dir: Path, packaging: dict) -> list[dict]:
    """Collect and merge formal SFX cues without semantic approximation."""
    if not isinstance(packaging, dict):
        raise ValueError("invalid packaging plan")
    try:
        selected = packaging["selected_variant_id"]
        known = {item["variant_id"] for item in packaging["variants"]}
        if selected not in known:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError("invalid packaging variants") from None
    candidates = []

    dynamic = packaging.get("dynamic_packaging", {})
    for item in dynamic.get("decisions", []) if isinstance(dynamic, dict) else []:
        cue = item.get("sfx_cue") if isinstance(item, dict) else None
        if (
            not isinstance(cue, dict)
            or item.get("execution_status") not in {"selected", "degraded"}
            or not isinstance(cue.get("cue_id"), str)
            or not isinstance(cue.get("at_us"), int)
        ):
            continue
        variant, scene = item.get("variant_id"), item.get("scene_id")
        if variant not in known or not isinstance(scene, str):
            continue
        candidates.append({
            "variant_id": variant, "scene_id": scene,
            "event_source": "dynamic_packaging",
            "event_ref": f"dynamic:{variant}:{scene}:{item.get('event_type', 'event')}",
            "cue_id": cue["cue_id"], "at_us": cue["at_us"], "priority": 0,
        })

    transitions = packaging.get("transition_motion", {})
    for item in transitions.get("decisions", []) if isinstance(transitions, dict) else []:
        if not isinstance(item, dict) or item.get("state") not in {"selected", "downgraded"}:
            continue
        cue, at_us = item.get("sfx_cue"), item.get("anchor_us")
        variant, anchor = item.get("variant_id"), item.get("anchor_id")
        if cue in {None, "none"} or not isinstance(cue, str) or not isinstance(at_us, int):
            continue
        if variant not in known or not isinstance(anchor, str):
            continue
        candidates.append({
            "variant_id": variant, "scene_id": anchor,
            "event_source": "transition_motion",
            "event_ref": f"transition:{variant}:{anchor}",
            "cue_id": cue, "at_us": at_us, "priority": 0,
        })

    creative = _optional_json(job_dir, "artifacts/04_scene_plan/creative_intent.json")
    cue_aliases = {"click": "ui.tap", "whoosh": "whoosh_horizontal"}
    for item in creative.get("intents", []):
        sfx = item.get("sfx") if isinstance(item, dict) else None
        interval = item.get("timeline_range") if isinstance(item, dict) else None
        if not isinstance(sfx, dict) or sfx.get("enabled") is False or not isinstance(interval, dict):
            continue
        cue = sfx.get("cue_id") or cue_aliases.get(sfx.get("event_type"))
        scene = item.get("scene_id")
        if not isinstance(cue, str) or not cue or not isinstance(scene, str):
            continue
        at_us = sfx.get("at_us")
        if not isinstance(at_us, int):
            at_us = interval.get("end_us") if sfx.get("relative_point") == "action_end" else interval.get("start_us")
        if not isinstance(at_us, int):
            continue
        variant = _version_id(item.get("variant_id"), known, selected)
        candidates.append({
            "variant_id": variant, "scene_id": scene,
            "event_source": "creative_intent",
            "event_ref": f"creative:{variant}:{scene}",
            "cue_id": cue, "at_us": at_us, "priority": 1,
        })

    scene_plan = _optional_json(job_dir, "artifacts/04_scene_plan/scene_plan.json")
    for item in scene_plan.get("scenes", []):
        anchor = item.get("sound_anchor") if isinstance(item, dict) else None
        scene = item.get("scene_id") if isinstance(item, dict) else None
        if (
            not isinstance(anchor, dict) or anchor.get("kind") != "SFX"
            or not isinstance(anchor.get("cue"), str) or not isinstance(anchor.get("at_us"), int)
            or not isinstance(scene, str)
        ):
            continue
        candidates.append({
            "variant_id": selected, "scene_id": scene,
            "event_source": "scene_plan",
            "event_ref": f"scene:{selected}:{scene}",
            "cue_id": anchor["cue"], "at_us": anchor["at_us"], "priority": 2,
        })

    merged = {}
    for event in sorted(candidates, key=lambda item: (
        item["priority"], _SOURCE_ORDER[item["event_source"]],
        item["variant_id"], item["at_us"], item["event_ref"],
    )):
        key = (event["variant_id"], event["at_us"])
        merged.setdefault(key, event)
    return sorted(merged.values(), key=lambda item: (
        item["variant_id"], item["at_us"], item["priority"], item["event_ref"],
    ))


def _decision(event: dict, *, state: str, reason: str, asset: dict | None = None, duration_us: int = 0) -> dict:
    identity = hashlib.sha256(
        f"{event['variant_id']}:{event['event_source']}:{event['event_ref']}:{event['cue_id']}:{event['at_us']}".encode(),
    ).hexdigest()[:16]
    fade = min(20_000, duration_us // 2)
    return {
        "decision_id": f"sfx_{identity}", "variant_id": event["variant_id"],
        "scene_id": event["scene_id"], "event_source": event["event_source"],
        "event_ref": event["event_ref"], "cue_id": event["cue_id"],
        "at_us": event["at_us"], "asset_id": asset["asset_id"] if asset else None,
        "asset_sha256": asset["sha256"] if asset else None, "source_start_us": 0,
        "duration_us": duration_us, "gain_db": asset["default_gain_db"] if asset else 0.0,
        "fade_in_us": fade, "fade_out_us": fade, "priority": event["priority"],
        "state": state, "reason": reason,
        "license_status": asset["license_status"] if asset else "not_applicable",
        "review_status": "pending",
    }


def plan_sfx_events(
    events: list[dict], catalog: dict, *, seed: int, duration_us: int,
    voice_intervals: list[tuple[int, int]],
) -> list[dict]:
    """Select exact-cue assets under the fixed voice-first density limits."""
    if not isinstance(seed, int) or isinstance(seed, bool) or seed < 0 or duration_us <= 0:
        raise ValueError("invalid SFX planning inputs")
    catalog = load_sfx_catalog(catalog)
    assets_by_cue = {}
    for asset in catalog["assets"]:
        for cue in asset["compatible_cues"]:
            assets_by_cue.setdefault(cue, []).append(asset)
    for assets in assets_by_cue.values():
        assets.sort(key=lambda item: item["asset_id"])

    decisions, selected_times, selected_scenes, asset_counts = [], [], set(), {}
    for event in sorted(events, key=lambda item: (
        item["variant_id"], item["at_us"], item["priority"], item["event_ref"],
    )):
        eligible = assets_by_cue.get(event["cue_id"], [])
        if not eligible:
            decisions.append(_decision(event, state="unmatched", reason="no_exact_cue_match"))
            continue
        offset = int.from_bytes(hashlib.sha256(
            f"{event['variant_id']}:{event['event_ref']}:{event['cue_id']}".encode(),
        ).digest()[:8], "big")
        asset = eligible[(seed + offset) % len(eligible)]
        event_duration = min(asset["duration_us"], max(0, duration_us - event["at_us"]))
        reason = None
        if event_duration <= 0:
            reason = "outside_timeline"
        elif asset["family"] == "vocal" and any(
            event["at_us"] < end and event["at_us"] + event_duration > start
            for start, end in voice_intervals
        ):
            reason = "vocal_overlaps_voice"
        elif event["scene_id"] in selected_scenes:
            reason = "scene_limit"
        elif selected_times and event["at_us"] - selected_times[-1] < 750_000:
            reason = "spacing_limit"
        elif len(selected_times) >= 5:
            reason = "video_limit"
        elif asset_counts.get(asset["asset_id"], 0) >= 2:
            reason = "asset_limit"
        if reason:
            decisions.append(_decision(
                event, state="suppressed", reason=reason, asset=asset,
                duration_us=event_duration,
            ))
            continue
        decisions.append(_decision(
            event, state="selected", reason="exact_cue_match", asset=asset,
            duration_us=event_duration,
        ))
        selected_times.append(event["at_us"])
        selected_scenes.add(event["scene_id"])
        asset_counts[asset["asset_id"]] = asset_counts.get(asset["asset_id"], 0) + 1
    return decisions


def plan_sfx_packaging(job_dir: Path, job: dict, packaging: dict, seed: int) -> dict:
    if not isinstance(job, dict) or not isinstance(packaging, dict):
        raise ValueError("invalid SFX packaging inputs")
    catalog = load_sfx_catalog()
    events = collect_sfx_events(job_dir, packaging)
    words_relative = packaging["caption_motion"]["word_timings_path"]
    words = _optional_json(job_dir, words_relative).get("words", [])
    try:
        voice_intervals = sorted(
            (item["start_us"], item["end_us"])
            for item in words
            if isinstance(item, dict)
        )
        if any(
            not isinstance(start, int) or not isinstance(end, int) or start < 0 or end <= start
            for start, end in voice_intervals
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError("invalid word timings for SFX planning") from None
    decisions = []
    for variant in sorted(packaging["variants"], key=lambda item: item["variant_id"]):
        timeline_path = regular_file(job_file(job_dir, variant["timeline_path"]), "SFX timeline")
        if sha256_path(timeline_path) != variant["timeline_sha256"]:
            raise ValueError("SFX timeline hash mismatch")
        try:
            timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
            duration_us = timeline["duration_us"]
            if timeline["video_id"] != variant["variant_id"] or not isinstance(duration_us, int):
                raise ValueError
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            raise ValueError("invalid SFX timeline") from None
        decisions.extend(plan_sfx_events(
            [item for item in events if item["variant_id"] == variant["variant_id"]],
            catalog, seed=seed, duration_us=duration_us, voice_intervals=voice_intervals,
        ))
    return {
        "track_id": "sfx_packaging", "state": "pending_verification",
        "mode": "structured_v1", "catalog_id": catalog["catalog_id"],
        "catalog_sha256": sha256_path(SFX_CATALOG_PATH), "seed": seed,
        "constraints": {
            "min_spacing_us": 750_000, "max_per_scene": 1,
            "max_per_video": 5, "max_asset_reuse": 2,
            "voice_first": True,
        },
        "decisions": decisions,
    }


def sfx_decisions_sha256(decisions: list[dict]) -> str:
    if not isinstance(decisions, list) or not all(isinstance(item, dict) for item in decisions):
        raise ValueError("invalid SFX decisions")
    try:
        canonical = json.dumps(
            decisions, ensure_ascii=False, allow_nan=False,
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("invalid SFX decisions") from error
    return hashlib.sha256(canonical).hexdigest()
