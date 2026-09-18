from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

from tiktok_remix.io import atomic_write_json
from tiktok_remix.packaging_contract import load_packaging_inputs, validate_packaged_timeline
from tiktok_remix.scripts import parse_product
from tiktok_remix.framework import legacy_word_timings_allowed, schema_matches, utc_now
from tiktok_remix.caption_motion import (
    CATALOG_PATH,
    load_caption_catalog,
    load_formal_words,
    plan_caption_assignments,
)
from tiktok_remix.transition_motion import build_structured_transition_motion
from tiktok_remix.sfx_packaging import plan_sfx_packaging


DYNAMIC_PACKAGING_CATALOG_PATH = (
    Path(__file__).parents[1]
    / "assets"
    / "dynamic-packaging-presets"
    / "catalog.json"
)
_DYNAMIC_PACKAGING_SCHEMA_PATH = (
    Path(__file__).parents[3]
    / "schemas"
    / "dynamic-packaging-preset-catalog.schema.json"
)
_DYNAMIC_PACKAGING_OBSERVATIONS_PATH = Path(
    "artifacts/07_compose/dynamic_packaging_observations.json"
)
_DYNAMIC_PACKAGING_OBSERVATIONS_SCHEMA_PATH = (
    Path(__file__).parents[3]
    / "schemas"
    / "dynamic-packaging-observations.schema.json"
)
_STICKER_CATALOG_PATH = (
    Path(__file__).parents[1] / "assets" / "sticker-presets" / "catalog.json"
)
_SCHEMA_ROOT = Path(__file__).parents[3] / "schemas"
_DYNAMIC_PACKAGING_RENDERERS = {
    "product_tracked_marker",
    "product_outline",
    "product_surface_sweep",
    "product_local_magnifier",
    "cta_generic_prompt",
}
_GENERIC_CTA_COPY = ["点击查看", "查看商品", "了解更多", "点击商品链接"]


def _dynamic_packaging_schema() -> dict:
    return json.loads(_DYNAMIC_PACKAGING_SCHEMA_PATH.read_text(encoding="utf-8"))


def _sticker_catalog_ids() -> set[str]:
    payload = json.loads(_STICKER_CATALOG_PATH.read_text(encoding="utf-8"))
    return {item["preset_id"] for item in payload["presets"]}


def load_dynamic_packaging_catalog(
    source: Path | dict = DYNAMIC_PACKAGING_CATALOG_PATH,
) -> dict:
    """Load the closed, approved product-emphasis and CTA effect catalog."""
    try:
        payload = copy.deepcopy(source) if isinstance(source, dict) else json.loads(
            Path(source).read_text(encoding="utf-8"),
        )
    except (OSError, TypeError, json.JSONDecodeError):
        raise ValueError("invalid dynamic packaging catalog") from None
    if not isinstance(payload, dict):
        raise ValueError("invalid dynamic packaging catalog")
    effects = payload.get("effects")
    if not isinstance(effects, list) or not all(isinstance(item, dict) for item in effects):
        raise ValueError("invalid dynamic packaging catalog")
    effect_ids = [item.get("effect_id") for item in effects]
    if len(effect_ids) != len(set(effect_ids)):
        raise ValueError("duplicate effect id")
    if any(item.get("renderer") not in _DYNAMIC_PACKAGING_RENDERERS for item in effects):
        raise ValueError("invalid renderer")
    try:
        if not schema_matches(payload, _dynamic_packaging_schema()):
            raise ValueError("invalid dynamic packaging catalog")
        if {item["effect_id"] for item in effects} != {
            "product.tracked_marker", "product.outline", "product.surface_sweep",
            "product.local_magnifier", "cta.generic_prompt",
        }:
            raise ValueError("invalid dynamic packaging catalog")
        if any(
            not 0 < item["duration_us"]["min"]
            <= item["duration_us"]["preferred"]
            <= item["duration_us"]["max"]
            for item in effects
        ):
            raise ValueError("invalid effect duration")
        if any(
            fallback not in _sticker_catalog_ids().union(effect_ids)
            for item in effects
            for fallback in item["fallback_ids"]
        ):
            raise ValueError("invalid fallback")
        cta_effect = next(item for item in effects if item["effect_id"] == "cta.generic_prompt")
        if cta_effect["allowed_copy"] != _GENERIC_CTA_COPY:
            raise ValueError("invalid CTA copy")
    except (OSError, KeyError, TypeError, json.JSONDecodeError, ValueError):
        raise
    return payload


def _dynamic_packaging_observations_schema() -> dict:
    return json.loads(
        _DYNAMIC_PACKAGING_OBSERVATIONS_SCHEMA_PATH.read_text(encoding="utf-8"),
    )


def _bbox_is_normalized(bbox: dict) -> bool:
    return (
        isinstance(bbox, dict)
        and bbox["x"] + bbox["width"] <= 1.0
        and bbox["y"] + bbox["height"] <= 1.0
    )


def _validate_dynamic_packaging_observations(payload: object) -> dict:
    try:
        if not schema_matches(payload, _dynamic_packaging_observations_schema()):
            raise ValueError("invalid dynamic packaging observations")
        observations = payload["observations"]
        keys = [
            (item["variant_id"], item["scene_id"])
            for item in observations
        ]
        if len(keys) != len(set(keys)):
            raise ValueError("multiple target observations for scene")
        for item in observations:
            times = [keyframe["at_us"] for keyframe in item["keyframes"]]
            if times != sorted(times) or len(times) != len(set(times)):
                raise ValueError("target keyframes must be strictly ordered")
            boxes = [keyframe["bbox"] for keyframe in item["keyframes"]]
            boxes.extend(region["bbox"] for region in item["occupied_regions"])
            if not all(_bbox_is_normalized(bbox) for bbox in boxes):
                raise ValueError("invalid normalized bbox")
    except (KeyError, TypeError, ValueError):
        raise
    return payload


def _job_observation_file(job_dir: Path, relative: object) -> Path:
    if not isinstance(relative, str) or not relative:
        raise ValueError("invalid observation path")
    root = Path(job_dir).resolve()
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        raise ValueError("invalid observation path") from None
    if Path(relative).is_absolute() or not candidate.is_file():
        raise ValueError("invalid observation path")
    return candidate


def load_dynamic_packaging_observations(job_dir: Path) -> dict:
    """Load and bind representative-frame target evidence inside one Job."""
    source = Path(job_dir) / _DYNAMIC_PACKAGING_OBSERVATIONS_PATH
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, TypeError, json.JSONDecodeError):
        raise ValueError("invalid dynamic packaging observations") from None
    if isinstance(payload, dict) and isinstance(payload.get("observations"), list):
        for item in payload["observations"]:
            if not isinstance(item, dict):
                continue
            for reference in item.get("evidence_frames", []):
                relative = reference.get("path") if isinstance(reference, dict) else reference
                frame = _job_observation_file(job_dir, relative)
                if not isinstance(reference, dict) or sha256_file(frame) != reference.get("sha256"):
                    raise ValueError("invalid observation evidence frame hash")
            if "mask_path" in item:
                mask = _job_observation_file(job_dir, item["mask_path"])
                if sha256_file(mask) != item.get("mask_sha256"):
                    raise ValueError("invalid observation mask hash")
    return _validate_dynamic_packaging_observations(payload)


def _formal_dynamic_artifact(
    job_dir: Path, relative: str, schema_name: str, artifact_id: str, job_id: str,
) -> dict:
    path = Path(job_dir) / relative
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        schema = json.loads((_SCHEMA_ROOT / schema_name).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise ValueError(f"invalid formal dynamic packaging input: {artifact_id}") from None
    if (
        path.is_symlink() or not isinstance(payload, dict)
        or not schema_matches(payload, schema)
        or payload.get("artifact_id") != artifact_id
        or payload.get("job_id") != job_id
    ):
        raise ValueError(f"invalid formal dynamic packaging input: {artifact_id}")
    return payload


def _approved_sticker_presets() -> list[dict]:
    try:
        index = json.loads(_STICKER_CATALOG_PATH.read_text(encoding="utf-8"))
        return [
            json.loads((_STICKER_CATALOG_PATH.parent / item["path"]).read_text(encoding="utf-8"))
            for item in index["presets"] if item.get("status") == "approved"
        ]
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        raise ValueError("invalid sticker catalog") from None


def build_structured_dynamic_packaging(job_dir: Path, job: dict, batch: dict) -> dict:
    """Bind current formal Job inputs to deterministic dynamic packaging decisions."""
    job_dir = Path(job_dir)
    job_id = job.get("job_id") if isinstance(job, dict) else None
    variants = batch.get("variants") if isinstance(batch, dict) else None
    if (
        not isinstance(job_id, str) or not job_id
        or batch.get("job_id") != job_id
        or not isinstance(variants, list) or not variants
        or len(variants) != len(set(variants))
    ):
        raise ValueError("invalid dynamic packaging batch identity")
    script = _formal_dynamic_artifact(
        job_dir, "artifacts/03_script/script.json", "script.schema.json", "script", job_id,
    )
    ledger = _formal_dynamic_artifact(
        job_dir, "artifacts/03_script/fact_ledger.json", "fact-ledger.schema.json",
        "fact_ledger", job_id,
    )
    scene_plan = _formal_dynamic_artifact(
        job_dir, "artifacts/04_scene_plan/scene_plan.json", "scene-plan.schema.json",
        "scene_plan", job_id,
    )
    variant_plans = _formal_dynamic_artifact(
        job_dir, "artifacts/04_scene_plan/variant_scene_plans.json",
        "variant-scene-plans.schema.json", "variant_scene_plans", job_id,
    )
    creative = _formal_dynamic_artifact(
        job_dir, "artifacts/04_scene_plan/creative_intent.json", "creative-intent.schema.json",
        "creative_intent", job_id,
    )
    try:
        timings = json.loads(
            (job_dir / "artifacts/05_assets_audio/timings.json").read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError):
        raise ValueError("invalid formal dynamic packaging input: timings") from None
    variant_input_refs = variant_plans.get("input_refs", [])
    scene_input_refs = scene_plan.get("input_refs", [])
    variant_refs = {
        item.get("ref_id"): item.get("revision")
        for item in variant_input_refs if isinstance(item, dict)
    }
    scene_refs = {
        item.get("ref_id"): item.get("revision")
        for item in scene_input_refs if isinstance(item, dict)
    }
    if (
        ledger.get("revision") != script["revision"]
        or scene_plan.get("script_id") != script["script_id"]
        or scene_plan.get("script_revision") != script["revision"]
        or variant_plans.get("revision") != scene_plan["revision"]
        or creative.get("revision") != variant_plans["revision"]
        or variant_plans.get("script_id") != script["script_id"]
        or variant_plans.get("script_revision") != script["revision"]
        or creative.get("script_id") != script["script_id"]
        or creative.get("script_revision") != script["revision"]
        or creative.get("input_refs") != variant_plans.get("input_refs")
        or len(variant_input_refs) != 3
        or len(scene_input_refs) != 2
        or set(variant_refs) != {"script", "materials", "product_facts_ref"}
        or variant_refs["script"] != script["revision"]
        or scene_refs != {
            "script": script["revision"], "materials": variant_refs["materials"],
        }
        or not isinstance(timings, dict)
        or not isinstance(timings.get("segments"), list)
        or {item.get("segment_id") for item in timings["segments"] if isinstance(item, dict)}
        != {item["segment_id"] for item in script["segments"]}
    ):
        raise ValueError("dynamic packaging input identity or revision mismatch")

    formal_variant_ids = {
        f"video_{variant.removeprefix('version_')}" for variant in variants
    }
    formal_variants = variant_plans["variants"]
    formal_variant_index = {
        item["variant_id"]: item for item in formal_variants
    }
    beat_ids = [item.get("beat_id") for item in variant_plans["semantic_beats"]]
    intent_keys = [
        (item.get("variant_id"), item.get("scene_id"), item.get("beat_id"))
        for item in creative["intents"]
    ]
    intent_index = dict(zip(intent_keys, creative["intents"]))
    scene_keys = [
        (variant["variant_id"], scene["scene_id"], scene["beat_id"])
        for variant in formal_variants for scene in variant["scenes"]
    ]
    if (
        variant_plans.get("variant_count") != len(variants)
        or len(formal_variant_index) != len(formal_variants)
        or set(formal_variant_index) != formal_variant_ids
        or len(beat_ids) != len(set(beat_ids))
        or set(beat_ids) != {key[2] for key in scene_keys}
        or any(
            len(variant["scenes"]) != len(beat_ids)
            or {scene["beat_id"] for scene in variant["scenes"]} != set(beat_ids)
            or len({scene["scene_id"] for scene in variant["scenes"]})
            != len(variant["scenes"])
            or any(
                not scene["scene_id"].startswith(
                    f"{variant['variant_id']}_scene_"
                )
                for scene in variant["scenes"]
            )
            for variant in formal_variants
        )
        or len(scene_keys) != len(set(scene_keys))
        or len(intent_keys) != len(set(intent_keys))
        or set(intent_keys) != set(scene_keys)
    ):
        raise ValueError("dynamic packaging formal scene identity mismatch")

    observations = load_dynamic_packaging_observations(job_dir)
    expected_observations = {
        (variant, scene["scene_id"])
        for variant in variants
        for scene in formal_variant_index[
            f"video_{variant.removeprefix('version_')}"
        ]["scenes"]
    }
    observation_keys = [
        (item["variant_id"], item["scene_id"])
        for item in observations["observations"]
    ]
    if len(observation_keys) != len(set(observation_keys)) or set(observation_keys) != expected_observations:
        raise ValueError("dynamic packaging observation identities mismatch")
    catalog = load_dynamic_packaging_catalog()
    stickers = _approved_sticker_presets()
    all_anchors = sorted({
        anchor for preset in stickers
        for anchor in [
            preset.get("placement", {}).get("anchor"),
            *preset.get("placement", {}).get("fallback_anchors", []),
        ] if isinstance(anchor, str) and anchor
    })
    scripts = {item["segment_id"]: item for item in script["segments"]}
    observed = {
        (item["variant_id"], item["scene_id"]): item
        for item in observations["observations"]
    }
    scenes = {}
    for variant in variants:
        formal_variant_id = f"video_{variant.removeprefix('version_')}"
        variant_scenes = []
        for scene in sorted(
            formal_variant_index[formal_variant_id]["scenes"],
            key=lambda item: (
                item["timeline_range"]["start_us"],
                item["timeline_range"]["end_us"], item["scene_id"],
            ),
        ):
            intent = intent_index[(formal_variant_id, scene["scene_id"], scene["beat_id"])]
            segment = scripts.get(scene["segment_id"])
            if (
                not isinstance(segment, dict)
                or intent.get("timeline_range") != scene["timeline_range"]
                or intent.get("spoken_phrase") != scene["spoken_phrase"]
                or scene.get("spoken_phrase") != segment.get("text")
                or intent.get("spoken_phrase") != segment.get("text")
                or scene.get("role") != segment["role"]
            ):
                raise ValueError("dynamic packaging scene identity mismatch")
            role = scene["role"]
            effect = intent.get("effect")
            tags = []
            if isinstance(effect, dict) and effect.get("enabled") is not False:
                if role in {"Product", "Demo", "Result", "Proof"}:
                    tags.extend(("product_reveal", "selling_point_highlight"))
                    if effect.get("target") in {"packaging", "packaging_text", "cap", "pump", "ingredient"}:
                        tags.append("product_detail_focus")
                if role in {"Offer", "CTA"}:
                    tags.extend(("purchase_guidance", "conversion_cta"))
            observation = observed.get((variant, scene["scene_id"]))
            variant_scenes.append({
                "scene_id": scene["scene_id"], "segment_id": scene["segment_id"],
                "role": role, "start_us": scene["timeline_range"]["start_us"],
                "end_us": scene["timeline_range"]["end_us"],
                "intent_tags": sorted(set(tags)), "available_anchors": all_anchors,
                "events": {"keyword_us": scene["timeline_range"]["start_us"]},
                "evidence_frames": copy.deepcopy(
                    observation["evidence_frames"] if observation else [],
                ),
            })
        scenes[variant] = variant_scenes
    seed = job.get("extensions", {}).get("dynamic_packaging_seed", 0)
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError("invalid dynamic packaging seed")
    decisions = plan_dynamic_packaging(
        variants, scenes, script["segments"], timings["segments"], ledger,
        observations, catalog, stickers, seed,
    )
    if {item["variant_id"] for item in decisions} != set(variants):
        raise ValueError("dynamic packaging decision identities mismatch")
    observations_path = _DYNAMIC_PACKAGING_OBSERVATIONS_PATH.as_posix()
    return {
        "track_id": "dynamic_packaging", "state": "pending_verification",
        "mode": "structured_v1", "catalog_id": catalog["catalog_id"],
        "catalog_sha256": sha256_file(DYNAMIC_PACKAGING_CATALOG_PATH),
        "observations_path": observations_path,
        "observations_sha256": sha256_file(job_dir / observations_path),
        "seed": seed, "decisions": decisions,
    }


_TRACK_BY_KIND = {
    "text": ("packaging:text", "text"),
    "caption": ("packaging:caption", "caption"),
    "image": ("packaging:image", "overlay"),
}


def _sticker_timing(policy: dict, scene: dict) -> dict | None:
    scene_start = scene["start_us"]
    scene_end = scene["end_us"]
    anchor_name = policy.get("anchor", "scene_start")
    if anchor_name == "scene_start":
        anchor_time = scene_start
    else:
        anchor_time = scene.get("events", {}).get(f"{anchor_name}_us")
        if not isinstance(anchor_time, int):
            return None
    start = max(scene_start, anchor_time - policy.get("anchor_offset_us", 0))
    available = scene_end - start
    minimum = policy["min_duration_us"]
    preferred = policy["preferred_duration_us"]
    maximum = policy["max_duration_us"]
    mode = policy["mode"]

    if mode == "loopable":
        cycle = policy["cycle_us"]
        repeat_count = min(available, maximum) // cycle
        duration = repeat_count * cycle
        speed = 1.0
    elif mode == "one_shot":
        min_speed, max_speed = policy.get("speed_range", [1.0, 1.0])
        shortest = max(minimum, round(preferred / max_speed))
        longest = min(maximum, round(preferred / min_speed))
        duration = min(available, longest)
        if duration < shortest:
            return None
        repeat_count = 1
        speed = preferred / duration
    elif mode == "scene_bound":
        duration = min(available, maximum)
        repeat_count = 1
        speed = 1.0
    else:
        raise ValueError(f"unsupported sticker duration mode: {mode}")

    if duration < minimum:
        return None
    return {
        "timeline_range": {"start_us": start, "end_us": start + duration},
        "duration_us": duration,
        "speed": round(speed, 4),
        "repeat_count": repeat_count,
    }


def plan_sticker(presets: list[dict], scene: dict) -> dict | None:
    """Return one reviewable sticker decision without mutating the timeline."""
    start = scene.get("start_us")
    end = scene.get("end_us")
    role = scene.get("role")
    if (
        not isinstance(start, int) or isinstance(start, bool)
        or not isinstance(end, int) or isinstance(end, bool)
        or end <= start or not isinstance(role, str) or not role
    ):
        raise ValueError("invalid sticker scene")

    scene_tags = set(scene.get("intent_tags", []))
    available_anchors = scene.get("available_anchors")
    decisions = []
    for preset in presets:
        rules = preset["scene_rules"]
        if role in rules.get("deny_roles", []):
            continue
        tag_matches = sorted(scene_tags.intersection(rules.get("semantic_tags", [])))
        role_match = role in rules.get("allow_roles", [])
        if not role_match and not tag_matches:
            continue

        placement = preset["placement"]
        anchors = [placement["anchor"], *placement.get("fallback_anchors", [])]
        anchor = anchors[0] if available_anchors is None else next(
            (item for item in anchors if item in available_anchors), None,
        )
        if anchor is None:
            continue
        timing = _sticker_timing(preset["duration_policy"], scene)
        if timing is None:
            continue
        score = (4 if role_match else 0) + 2 * len(tag_matches)
        decisions.append({
            "scene_id": scene.get("scene_id"),
            "preset_id": preset["preset_id"],
            "match_score": score,
            "match_reasons": ([f"role:{role}"] if role_match else [])
            + [f"tag:{tag}" for tag in tag_matches],
            "anchor": anchor,
            **timing,
            "scene_evidence": {
                "role": role,
                "intent_tags": sorted(scene_tags),
                "events": scene.get("events", {}),
                "evidence_frames": scene.get("evidence_frames", []),
            },
            "review_status": "pending",
        })
    return min(
        decisions,
        key=lambda item: (-item["match_score"], item["preset_id"]),
    ) if decisions else None


def _seed_index(seed: int, size: int, *parts: str) -> int:
    digest = hashlib.sha256(":".join((str(seed), *parts)).encode("utf-8")).digest()
    return int.from_bytes(digest, "big") % size


def _decision_timing(scene: dict, timing: dict | None, effect: dict) -> tuple[int, int]:
    start = timing.get("start_us") if isinstance(timing, dict) else scene["start_us"]
    end_limit = timing.get("end_us") if isinstance(timing, dict) else scene["end_us"]
    if (
        not isinstance(start, int) or isinstance(start, bool)
        or not isinstance(end_limit, int) or isinstance(end_limit, bool)
    ):
        raise ValueError("invalid packaging timing")
    if (
        end_limit <= start
        or end_limit <= scene["start_us"]
        or start >= scene["end_us"]
    ):
        raise ValueError("packaging timing outside scene")
    start = max(scene["start_us"], start)
    end = min(scene["end_us"], end_limit, start + effect["duration_us"]["preferred"])
    if end <= start:
        raise ValueError("packaging timing outside scene")
    return start, end


def _packaging_safety(scene: dict, observation: dict | None) -> dict:
    issues = []
    if observation is None:
        issues.append("missing_target")
    else:
        kinds = {region["kind"] for region in observation["occupied_regions"]}
        missing = sorted({"person", "product"} - kinds)
        if missing:
            issues.append("missing_occupied_regions:" + ",".join(missing))
        if observation.get("known_collision"):
            issues.append("known_collision")
    anchors = scene.get("available_anchors")
    if not isinstance(anchors, list) or not anchors:
        issues.append("missing_safe_area")
    status = (
        "failed" if any(issue in {"missing_target", "known_collision", "missing_safe_area"}
                        for issue in issues)
        else "manual_review_required" if issues
        else "passed"
    )
    return {"status": status, "issues": issues}


def _target_payload(observation: dict | None) -> dict | None:
    if observation is None:
        return None
    target = {
        "target_id": observation["target_id"],
        "target_kind": observation["target_kind"],
        "confidence": observation["confidence"],
        "keyframes": copy.deepcopy(observation["keyframes"]),
    }
    if "mask_path" in observation:
        target.update(
            mask_path=observation["mask_path"],
            mask_sha256=observation["mask_sha256"],
        )
    return target


def plan_dynamic_packaging(
    variants: list[str], scenes: dict[str, list[dict]],
    script_segments: list[dict], timing_segments: list[dict],
    fact_ledger: dict, observations: dict, catalog: dict,
    sticker_presets: list[dict], seed: int,
) -> list[dict]:
    """Plan bounded product emphasis and fact-bound CTA decisions."""
    if (
        not isinstance(variants, list) or not variants
        or any(not isinstance(item, str) or not item for item in variants)
        or len(variants) != len(set(variants))
        or not isinstance(scenes, dict)
        or not isinstance(script_segments, list)
        or not isinstance(timing_segments, list)
        or not isinstance(fact_ledger, dict)
        or not isinstance(fact_ledger.get("entries"), list)
        or not isinstance(sticker_presets, list)
        or not isinstance(seed, int) or isinstance(seed, bool)
    ):
        raise ValueError("invalid dynamic packaging inputs")
    catalog = load_dynamic_packaging_catalog(catalog)
    observations = _validate_dynamic_packaging_observations(observations)
    scripts = {
        item.get("segment_id"): item for item in script_segments
        if isinstance(item, dict) and isinstance(item.get("segment_id"), str)
    }
    timings = {
        item.get("segment_id"): item for item in timing_segments
        if isinstance(item, dict) and isinstance(item.get("segment_id"), str)
    }
    ledger = {
        item.get("segment_id"): item for item in fact_ledger["entries"]
        if isinstance(item, dict) and isinstance(item.get("segment_id"), str)
    }
    observed = {
        (item["variant_id"], item["scene_id"]): item
        for item in observations["observations"]
    }
    product_effects = [
        item for item in catalog["effects"] if item["effect_id"] != "cta.generic_prompt"
    ]
    cta_effect = next(
        item for item in catalog["effects"] if item["effect_id"] == "cta.generic_prompt"
    )
    decisions = []

    for variant_id in variants:
        variant_scenes = scenes.get(variant_id)
        if not isinstance(variant_scenes, list):
            raise ValueError("invalid variant scenes")
        scene_ids = [
            scene.get("scene_id") if isinstance(scene, dict) else None
            for scene in variant_scenes
        ]
        if len(scene_ids) != len(set(scene_ids)):
            raise ValueError("duplicate scene id")
        if any(
            item["variant_id"] == variant_id and item["scene_id"] not in scene_ids
            for item in observations["observations"]
        ):
            raise ValueError("target observation has no matching scene")
        for scene in variant_scenes:
            if (
                not isinstance(scene, dict)
                or not isinstance(scene.get("scene_id"), str)
                or not isinstance(scene.get("segment_id"), str)
                or not isinstance(scene.get("role"), str)
                or not isinstance(scene.get("start_us"), int)
                or isinstance(scene.get("start_us"), bool)
                or not isinstance(scene.get("end_us"), int)
                or isinstance(scene.get("end_us"), bool)
                or scene["end_us"] <= scene["start_us"]
                or not isinstance(scene.get("intent_tags", []), list)
            ):
                raise ValueError("invalid dynamic packaging scene")
            scene_id = scene["scene_id"]
            segment_id = scene["segment_id"]
            script = scripts.get(segment_id)
            timing = timings.get(segment_id)
            observation = observed.get((variant_id, scene_id))
            if observation is not None and any(
                keyframe["at_us"] < scene["start_us"]
                or keyframe["at_us"] >= scene["end_us"]
                for keyframe in observation["keyframes"]
            ):
                raise ValueError("target keyframe outside scene")
            tags = set(scene.get("intent_tags", []))
            candidates = sorted(
                (
                    effect for effect in product_effects
                    if scene["role"] in effect["allow_roles"]
                    and tags.intersection(effect["semantic_tags"])
                ),
                key=lambda item: item["effect_id"],
            )
            if candidates:
                effect = candidates[_seed_index(seed, len(candidates), variant_id, scene_id)]
                start_us, end_us = _decision_timing(scene, timing, effect)
                safety = _packaging_safety(scene, observation)
                reasons = []
                if timing is None or end_us - start_us < effect["duration_us"]["min"]:
                    reasons.append("missing_timing")
                if observation is None or observation["confidence"] < 0.5:
                    reasons.append("missing_target")
                if "bbox" in effect["requires"] and observation is None:
                    reasons.append("missing_bbox")
                if "mask" in effect["requires"] and (
                    observation is None or "mask_path" not in observation
                ):
                    reasons.append("missing_mask")
                selected_effect_id = effect["effect_id"]
                execution_status = "selected"
                placement = {
                    "anchor": scene.get("available_anchors", [None])[0]
                    if scene.get("available_anchors") else None,
                    "fallback_anchors": scene.get("available_anchors", [])[1:],
                    "bbox": (
                        copy.deepcopy(observation["keyframes"][0]["bbox"])
                        if observation is not None else None
                    ),
                }
                if reasons:
                    fallback_presets = [
                        preset for preset in sticker_presets
                        if isinstance(preset, dict)
                        and preset.get("preset_id") in effect["fallback_ids"]
                    ]
                    fallback = plan_sticker(fallback_presets, scene) if fallback_presets else None
                    fallback_range = fallback.get("timeline_range", {}) if fallback else {}
                    fallback_start = fallback_range.get("start_us")
                    fallback_end = fallback_range.get("end_us")
                    fallback_minimum = next((
                        preset["duration_policy"]["min_duration_us"]
                        for preset in fallback_presets
                        if preset["preset_id"] == fallback.get("preset_id")
                    ), None) if fallback else None
                    fallback_valid = (
                        fallback is not None
                        and isinstance(fallback_start, int) and not isinstance(fallback_start, bool)
                        and isinstance(fallback_end, int) and not isinstance(fallback_end, bool)
                        and scene["start_us"] <= fallback_start < fallback_end <= scene["end_us"]
                        and isinstance(fallback_minimum, int) and not isinstance(fallback_minimum, bool)
                        and fallback_end - fallback_start == fallback["duration_us"]
                        and fallback["duration_us"] >= fallback_minimum
                    )
                    if fallback_valid and "missing_target" not in reasons:
                        selected_effect_id = fallback["preset_id"]
                        placement["anchor"] = fallback["anchor"]
                        start_us, end_us = fallback_start, fallback_end
                        execution_status = "degraded"
                    else:
                        execution_status = "cancelled"
                if safety["status"] == "failed":
                    execution_status = "cancelled"
                decisions.append({
                    "variant_id": variant_id, "scene_id": scene_id,
                    "event_type": "product_emphasis",
                    "target": _target_payload(observation),
                    "source_evidence": {
                        "segment_id": segment_id,
                        "intent_tags": sorted(tags),
                        "fact_refs": copy.deepcopy(script.get("fact_refs", []))
                        if isinstance(script, dict) else [],
                        "timing_segment_id": segment_id if timing is not None else None,
                        "evidence_frames": copy.deepcopy(
                            observation["evidence_frames"] if observation else [],
                        ),
                    },
                    "effect_id": selected_effect_id,
                    "start_us": start_us, "end_us": end_us,
                    "placement": placement, "intensity": "medium", "sfx_cue": None,
                    "fallback": {
                        "original_effect_id": effect["effect_id"],
                        "reasons": reasons,
                    },
                    "execution_status": execution_status,
                    "safety": safety, "review_status": "pending",
                })

            if isinstance(script, dict) and script.get("role") in {"Offer", "CTA"}:
                cta_scene = copy.deepcopy(scene)
                cta_scene["role"] = script["role"]
                cta_scene["intent_tags"] = sorted(tags.union(cta_effect["semantic_tags"]))
                cta_stickers = [
                    preset for preset in sticker_presets
                    if isinstance(preset, dict)
                    and preset.get("preset_id") in cta_effect["fallback_ids"]
                ]
                sticker = plan_sticker(cta_stickers, cta_scene) if cta_stickers else None
                start_us, end_us = _decision_timing(scene, timing, cta_effect)
                safety = _packaging_safety(scene, observation)
                ledger_entry = ledger.get(segment_id, {})
                fact_refs = script.get("fact_refs", [])
                authorization_type = script.get("authorization_type")
                refs_valid = (
                    isinstance(fact_refs, list)
                    and all(isinstance(item, str) and item for item in fact_refs)
                )
                ledger_matches = (
                    isinstance(script.get("text"), str) and bool(script["text"])
                    and refs_valid
                    and ledger_entry.get("text") == script["text"]
                    and ledger_entry.get("fact_refs") == fact_refs
                    and ledger_entry.get("authorization_type") == authorization_type
                )
                approved = ledger_matches and (
                    authorization_type == "approved_cta"
                    or authorization_type == "fact_bound" and bool(fact_refs)
                )
                cta_copy = script.get("text") if approved else cta_effect["allowed_copy"][
                    _seed_index(seed, len(cta_effect["allowed_copy"]), variant_id, scene_id, "cta")
                ]
                reasons = [] if approved else ["unverified_offer_copy"]
                if timing is None or end_us - start_us < cta_effect["duration_us"]["min"]:
                    reasons.append("missing_timing")
                execution_status = "cancelled" if safety["status"] == "failed" or "missing_timing" in reasons else (
                    "degraded" if reasons else "selected"
                )
                decisions.append({
                    "variant_id": variant_id, "scene_id": scene_id,
                    "event_type": "cta",
                    "target": {"target_id": "purchase_entry", "target_kind": "purchase_entry"},
                    "source_evidence": {
                        "segment_id": segment_id,
                        "intent_tags": sorted(tags),
                        "fact_refs": copy.deepcopy(fact_refs) if refs_valid else [],
                        "authorization_type": authorization_type if approved else None,
                        "timing_segment_id": segment_id if timing is not None else None,
                        "cta_copy": cta_copy,
                    },
                    "effect_id": cta_effect["effect_id"],
                    "start_us": start_us, "end_us": end_us,
                    "placement": {
                        "anchor": sticker["anchor"] if sticker else (
                            scene.get("available_anchors", [None])[0]
                            if scene.get("available_anchors") else None
                        ),
                        "fallback_anchors": scene.get("available_anchors", [])[1:],
                        "bbox": None,
                    },
                    "intensity": "medium",
                    "sfx_cue": {"cue_id": "ui.tap", "at_us": start_us},
                    "fallback": {
                        "original_effect_id": cta_effect["effect_id"],
                        "reasons": reasons,
                    },
                    "execution_status": execution_status,
                    "safety": safety, "review_status": "pending",
                })
    return decisions


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def packaging_plan_sha256(packaging: dict) -> str:
    """Hash the immutable packaging intent, excluding derived verification evidence."""
    if not isinstance(packaging, dict):
        raise ValueError("invalid packaging plan")
    plan = copy.deepcopy(packaging)
    plan.pop("packaging_plan_sha256", None)
    for layer in ("caption_motion", "dynamic_packaging", "transition_motion", "sfx_packaging"):
        value = plan.get(layer)
        if isinstance(value, dict):
            value.pop("state", None)
            if layer == "sfx_packaging":
                for decision in value.get("decisions", []):
                    if isinstance(decision, dict):
                        decision.pop("review_status", None)
    variants = plan.get("variants")
    if isinstance(variants, list):
        for variant in variants:
            if isinstance(variant, dict):
                variant.pop("hyperframes", None)
    try:
        canonical = json.dumps(
            plan, ensure_ascii=False, allow_nan=False,
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("invalid packaging plan") from error
    return hashlib.sha256(canonical).hexdigest()


def roughcut_timeline_path(version_dir: Path) -> Path:
    current = Path(version_dir) / "timeline.roughcut.json"
    legacy = Path(version_dir) / "timeline.json"
    if current.is_file():
        return current
    if legacy.is_file():
        return legacy
    raise ValueError("missing roughcut timeline")


def _accepted_roughcut(version_dir: Path) -> bool:
    version_dir = Path(version_dir)
    output = version_dir / "roughcut.mp4"
    report_path = version_dir / "roughcut_qc.json"
    if not report_path.is_file():
        report_path = version_dir / "qc.json"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        return (
            output.is_file()
            and report.get("status") in {"accepted", "qc_passed"}
            and report.get("sha256") == sha256_file(output)
        )
    except (OSError, json.JSONDecodeError, AttributeError):
        return False


def _ranges_overlap(operations: list[dict]) -> bool:
    end = -1
    for operation in sorted(operations, key=lambda item: (item["start_us"], item["end_us"])):
        if operation["start_us"] < end:
            return True
        end = operation["end_us"]
    return False


def _segment(
    operation: dict,
    *,
    asset_kind: str,
    source_id: str,
    source_fingerprint: str,
    asset_path: str = None,
) -> dict:
    duration = operation["end_us"] - operation["start_us"]
    segment = {
        "segment_id": operation["operation_id"],
        "asset_kind": asset_kind,
        "text": operation["text"] if asset_kind == "text" else "",
        "source_range": {"start_us": 0, "end_us": duration},
        "timeline_range": {"start_us": operation["start_us"], "end_us": operation["end_us"]},
        "volume": 1.0,
        "opacity": 1.0,
        "speed": 1.0,
        "style_preset": operation["style_preset"],
        "transform": {"x": 0.0, "y": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation_deg": 0.0},
        "keyframes": [],
        "provenance": {
            "source_id": source_id,
            "source_fingerprint": source_fingerprint,
        },
    }
    if asset_path is not None:
        segment["asset_path"] = asset_path
        segment["provenance"]["source_id"] = asset_path
    return segment


def _job_asset(job_dir: Path, value: str) -> tuple[Path, str]:
    candidate = Path(value)
    if candidate.is_absolute() or ".." in candidate.parts or "\\" in value:
        raise ValueError("packaging asset must be inside the job")
    path = (Path(job_dir) / candidate).resolve()
    try:
        relative = path.relative_to(Path(job_dir).resolve())
    except ValueError as error:
        raise ValueError("packaging asset must be inside the job") from error
    if not path.is_file():
        raise ValueError("packaging asset does not exist")
    return path, relative.as_posix()


def _append_track(packaged: dict, track_id: str, track_type: str, segment: dict) -> None:
    track = next((item for item in packaged["tracks"] if item["track_id"] == track_id), None)
    if track is None:
        track = {"track_id": track_id, "type": track_type, "segments": []}
        packaged["tracks"].append(track)
    track["segments"].append(segment)


def _approved_text_sources(job_dir: Path) -> dict[str, tuple[str, str]]:
    try:
        script = json.loads(
            (Path(job_dir) / "scripts" / "script.json").read_text(
                encoding="utf-8",
            ),
        )
        product = parse_product(Path(job_dir) / "product.md")
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError("invalid approved script sources") from error
    if not isinstance(script, dict) or script.get("approved") is not True:
        raise ValueError("packaging text requires an approved script source")
    candidates = {}
    for segment in script.get("segments", []):
        if not isinstance(segment, dict):
            continue
        segment_id = segment.get("segment_id")
        if not isinstance(segment_id, str) or not segment_id:
            continue
        for field in ("text", "highlight_text"):
            text = segment.get(field)
            if isinstance(text, str) and text:
                candidates.setdefault(text, []).append(
                    f"{segment_id}:{field}",
                )
        fact_refs = segment.get("fact_refs", [])
        if isinstance(fact_refs, list):
            for fact_id in fact_refs:
                text = product.get("facts", {}).get(fact_id)
                if isinstance(text, str) and text:
                    candidates.setdefault(text, []).append(
                        f"{segment_id}:{fact_id}",
                    )
    return {
        text: (
            min(source_ids),
            hashlib.sha256(
                f"{min(source_ids)}\0{text}".encode("utf-8"),
            ).hexdigest(),
        )
        for text, source_ids in candidates.items()
    }


def _target(packaged: dict, operation: dict) -> tuple[dict, dict]:
    wanted = operation["target"]
    matches = [
        (track, segment)
        for track in packaged["tracks"]
        if track.get("track_id") == wanted["track_id"]
        for segment in track.get("segments", [])
        if segment.get("segment_id") == wanted["segment_id"]
    ]
    if len(matches) != 1:
        raise ValueError("packaging operation target must resolve uniquely")
    track, segment = matches[0]
    if segment.get("timeline_range") != {
        "start_us": operation["start_us"],
        "end_us": operation["end_us"],
    }:
        raise ValueError("operation range must equal target timeline range")
    return track, segment


def _promote_segment(track: dict, segment: dict) -> None:
    if "asset_kind" in segment:
        return
    segment.update({
        "asset_kind": (
            "video" if track["type"] == "video"
            else "audio" if track["type"] in {"voice", "music"}
            else "text"
        ),
        "text": "",
        "opacity": 1.0,
        "speed": 1.0,
        "style_preset": "source.default",
        "keyframes": [],
    })


def _source_duration_us(job_dir: Path, segment: dict) -> int:
    try:
        materials = json.loads(
            (Path(job_dir) / "materials" / "materials.json").read_text(
                encoding="utf-8",
            ),
        )
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError("speed source duration is not proven") from error
    source_id = segment["provenance"]["source_id"]
    matches = [
        clip for clip in materials.get("clips", [])
        if isinstance(clip, dict)
        and source_id in {clip.get("clip_id"), clip.get("file")}
        and isinstance(clip.get("duration"), (int, float))
        and not isinstance(clip["duration"], bool)
    ]
    if len(matches) != 1:
        raise ValueError("speed source duration is not proven")
    return round(matches[0]["duration"] * 1_000_000)


def _apply_targeted_operation(
    job_dir: Path, packaged: dict, operation: dict,
) -> None:
    track, segment = _target(packaged, operation)
    _promote_segment(track, segment)
    duration = (
        segment["timeline_range"]["end_us"]
        - segment["timeline_range"]["start_us"]
    )
    if operation["kind"] == "keyframe":
        frames = []
        for frame in operation["parameters"]["keyframes"]:
            if frame["offset_us"] > duration:
                raise ValueError("keyframe offset outside target range")
            if frame["property"] == "scale":
                frames.extend([
                    {**frame, "property": "scale_x"},
                    {**frame, "property": "scale_y"},
                ])
            else:
                frames.append(dict(frame))
        segment["keyframes"].extend(frames)
        segment["keyframes"].sort(
            key=lambda frame: (
                frame["offset_us"],
                frame["property"],
            ),
        )
        return
    if operation["kind"] == "speed":
        if track["type"] != "video":
            raise ValueError("speed target must be video")
        rate = operation["parameters"]["rate"]
        source_start = segment["source_range"]["start_us"]
        source_end = source_start + round(duration * rate)
        if source_end > _source_duration_us(job_dir, segment):
            raise ValueError("speed source duration is not available")
        segment["speed"] = rate
        segment["source_range"]["end_us"] = source_end
        return
    if track["type"] != "music":
        raise ValueError("audio-fade target must be music")
    fade_in = operation["parameters"]["fade_in_us"]
    fade_out = operation["parameters"]["fade_out_us"]
    if fade_in + fade_out > duration:
        raise ValueError("audio-fade exceeds target range")
    volume = segment["volume"]
    frames = []
    if fade_in:
        frames.extend([
            {"offset_us": 0, "property": "volume", "value": 0.0},
            {"offset_us": fade_in, "property": "volume", "value": volume},
        ])
    if fade_out:
        frames.extend([
            {
                "offset_us": duration - fade_out,
                "property": "volume",
                "value": volume,
            },
            {"offset_us": duration, "property": "volume", "value": 0.0},
        ])
    if not frames:
        frames = [
            {"offset_us": 0, "property": "volume", "value": volume},
            {"offset_us": duration, "property": "volume", "value": volume},
        ]
    segment["keyframes"].extend(frames)
    segment["keyframes"].sort(key=lambda frame: frame["offset_us"])


def _apply_operations(job_dir: Path, packaged: dict, operations: list[dict]) -> None:
    operation_ids = [operation["operation_id"] for operation in operations]
    if len(operation_ids) != len(set(operation_ids)):
        raise ValueError("duplicate operation_id")
    existing_track_ids = {
        track.get("track_id") for track in packaged["tracks"] if isinstance(track, dict)
    }
    for kind, (track_id, _) in _TRACK_BY_KIND.items():
        if any(operation["kind"] == kind for operation in operations) and track_id in existing_track_ids:
            raise ValueError("portable track collision")
    by_track = {}
    for operation in operations:
        kind = operation["kind"]
        if kind in _TRACK_BY_KIND:
            by_track.setdefault(kind, []).append(operation)
        elif kind == "transition":
            by_track.setdefault("transitions", []).append(operation)
        elif kind == "effect":
            by_track.setdefault("effects", []).append(operation)
    if any(_ranges_overlap(items) for items in by_track.values()):
        raise ValueError("portable track overlap")

    text_sources = (
        _approved_text_sources(job_dir)
        if any(operation["kind"] in {"text", "caption"} for operation in operations)
        else {}
    )
    for operation in operations:
        kind = operation["kind"]
        if kind in {"text", "caption"}:
            source = text_sources.get(operation["text"])
            if source is None:
                raise ValueError(
                    "packaging text must exactly match an approved script source",
                )
            track_id, track_type = _TRACK_BY_KIND[kind]
            _append_track(packaged, track_id, track_type, _segment(
                operation,
                asset_kind="text",
                source_id=source[0],
                source_fingerprint=source[1],
            ))
        elif kind == "image":
            path, relative = _job_asset(job_dir, operation["text"])
            track_id, track_type = _TRACK_BY_KIND[kind]
            _append_track(packaged, track_id, track_type, _segment(
                operation,
                asset_kind="image",
                source_id=relative,
                asset_path=relative,
                source_fingerprint=sha256_file(path),
            ))
        elif kind == "transition":
            packaged["transitions"].append({
                "operation_id": operation["operation_id"], "capability": operation["capability"],
                "preset": operation["style_preset"], "start_us": operation["start_us"], "end_us": operation["end_us"],
            })
        elif kind == "effect":
            packaged["effects"].append({
                "operation_id": operation["operation_id"], "capability": operation["capability"],
                "preset": operation["style_preset"], "start_us": operation["start_us"], "end_us": operation["end_us"],
            })
        elif kind in {"speed", "keyframe", "audio-fade"}:
            continue
        else:
            raise ValueError("unsupported packaging operation")
    for operation in operations:
        if operation["kind"] in {"speed", "keyframe", "audio-fade"}:
            _apply_targeted_operation(job_dir, packaged, operation)


def plan_packaging(job_dir: Path, version_dir: Path) -> dict:
    if not _accepted_roughcut(version_dir):
        raise ValueError("roughcut must pass QC before packaging")
    timeline_path = roughcut_timeline_path(version_dir)
    try:
        roughcut = json.loads(timeline_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError("invalid roughcut timeline") from error
    if not isinstance(roughcut, dict) or not isinstance(roughcut.get("tracks"), list):
        raise ValueError("invalid roughcut timeline")
    template, _ = load_packaging_inputs(job_dir)
    packaged = copy.deepcopy(roughcut)
    packaged.update({
        "version": "2.0",
        "parent_timeline_sha256": sha256_file(timeline_path),
        "required_capabilities": sorted({operation["capability"] for operation in template["operations"]}),
        "transitions": [],
        "effects": [],
    })
    _apply_operations(job_dir, packaged, template["operations"])
    validate_packaged_timeline(packaged)
    return packaged


def write_packaged_timeline(job_dir: Path, version_dir: Path) -> Path:
    output = Path(version_dir) / "timeline.packaged.json"
    atomic_write_json(output, plan_packaging(job_dir, version_dir))
    return output


def _formal_selection(path: Path, *, style: bool) -> dict:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError("invalid formal preset selection") from error
    expected = {"version", "preset_id", "revision", "parameters"}
    if (
        not isinstance(payload, dict)
        or set(payload) != expected
        or payload["version"] != "2.0"
        or not isinstance(payload["preset_id"], str)
        or not payload["preset_id"]
        or not isinstance(payload["revision"], int)
        or isinstance(payload["revision"], bool)
        or payload["revision"] < 1
        or not isinstance(payload["parameters"], dict)
    ):
        raise ValueError("invalid formal preset selection")
    if style:
        if set(payload["parameters"]) != {"colors", "font_family", "safe_area"}:
            raise ValueError("invalid formal visual style selection")
    elif set(payload["parameters"]) != {"product_source_id"}:
        raise ValueError("invalid formal packaging selection")
    return payload


def anchor_packaging_plan(job_dir: Path, job: dict, batch: dict, assets: dict, revision: int, edit_revision: int) -> dict:
    """Record separate native packaging tracks; the FFmpeg preview is never an editor main track."""
    captions = [item for item in assets["assets"] if item.get("kind") == "caption"]
    if len(captions) != 1:
        raise ValueError("compose requires exactly one caption asset")
    voices = [item for item in assets["assets"] if item.get("kind") == "voice"]
    if len(voices) != 1:
        raise ValueError("compose requires exactly one voice asset")
    word_assets = [item for item in assets["assets"] if item.get("kind") == "word_timings"]
    if len(word_assets) > 1:
        raise ValueError("formal word timings required")
    if word_assets:
        word_timings_path, word_timings_relative = _job_asset(job_dir, word_assets[0].get("file"))
        if sha256_file(word_timings_path) != word_assets[0].get("sha256"):
            raise ValueError("formal word timings integrity mismatch")
    else:
        if not legacy_word_timings_allowed(job_dir):
            raise ValueError("Audio Plan 1.1 requires word timings manifest asset")
        word_timings_relative = "artifacts/05_assets_audio/word_timings.json"
        word_timings_path, _ = _job_asset(job_dir, word_timings_relative)
    timings_path = Path(job_dir) / "artifacts/05_assets_audio/timings.json"
    script_path = Path(job_dir) / "artifacts/03_script/script.json"
    if not script_path.is_file():
        script_path = Path(job_dir) / "scripts/script.json"
    try:
        timings = json.loads(timings_path.read_text(encoding="utf-8"))
        script = json.loads(script_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise ValueError("invalid formal caption inputs") from None
    if not isinstance(timings, dict) or not isinstance(script, dict):
        raise ValueError("invalid formal caption inputs")
    words = load_formal_words(
        word_timings_path, timings,
        expected_audio_sha256=voices[0]["sha256"],
        expected_script_sha256=sha256_file(script_path),
    )
    catalog = load_caption_catalog()
    extensions = job.get("extensions", {})
    seed = extensions.get("caption_seed", 0)
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError("invalid caption seed")
    context = {
        "roles": [
            item["role"] for item in script.get("segments", [])
            if isinstance(item, dict) and isinstance(item.get("role"), str)
        ],
        "text_density": len(words) / max(1, len(timings.get("segments", []))),
        "safe_layouts": ["top_safe", "center_safe", "lower_safe"],
    }
    if "caption_preset_ids" in extensions:
        context["allowed_preset_ids"] = extensions["caption_preset_ids"]
    assignments = plan_caption_assignments(
        batch["variants"], catalog, context, seed,
    )
    template_path = Path(job_dir) / job["templates"]["packaging"]
    style_path = Path(job_dir) / "templates" / "visual-style.json"
    template = _formal_selection(template_path, style=False)
    style = _formal_selection(style_path, style=True)
    selected_variant_id = job.get("extensions", {}).get("selected_variant_id", batch["variants"][0])
    if selected_variant_id not in batch["variants"]:
        raise ValueError("selected variant is not in the edit batch")
    plan = {
        "schema_version": "1.0.0", "artifact_id": "packaging", "job_id": job["job_id"],
        "revision": revision, "generated_at": utc_now(),
        "produced_by": {"stage": "07_compose", "module": "tiktok-smart-remixer", "version": "2.0.0"},
        "input_refs": [
            {"ref_type": "artifact", "ref_id": "edit_decisions", "revision": edit_revision},
            {"ref_type": "artifact", "ref_id": "asset_manifest", "revision": assets["revision"]},
            {"ref_type": "template", "ref_id": job["templates"]["packaging"]},
            {"ref_type": "template", "ref_id": "templates/visual-style.json"},
        ],
        "extensions": {}, "version": "1.0", "run_id": batch["run_id"],
        "selected_variant_id": selected_variant_id,
        "source_batch_sha256": sha256_file(Path(job_dir) / "artifacts/06_edit/batch_manifest.json"),
        "template_sha256": sha256_file(template_path),
        "style_sha256": sha256_file(style_path),
        "preset": {key: template[key] for key in ("preset_id", "revision", "parameters")},
        "visual_style": {"preset_id": style["preset_id"], "revision": style["revision"]},
        "preview_mp4_capcut_main_track": False,
        "caption_motion": {
            "track_id": "caption_motion", "source_asset_id": captions[0]["asset_id"],
            "state": "pending_verification", "catalog_id": catalog["catalog_id"],
            "catalog_sha256": sha256_file(CATALOG_PATH),
            "word_timings_path": word_timings_relative,
            "word_timings_sha256": sha256_file(word_timings_path),
            "seed": seed, "assignments": assignments,
        },
        "dynamic_packaging": build_structured_dynamic_packaging(job_dir, job, batch),
        "transition_motion": build_structured_transition_motion(job_dir, job, batch),
        "variants": [{
            "variant_id": variant_id,
            "timeline_path": f"renders/variants/{variant_id}/timeline.json",
            "timeline_sha256": sha256_file(Path(job_dir) / f"renders/variants/{variant_id}/timeline.json"),
            "anchor_cut_path": f"renders/variants/{variant_id}/anchor-cut.mp4",
            "preview_path": f"renders/variants/{variant_id}/preview.mp4",
        } for variant_id in batch["variants"]],
    }
    plan["sfx_packaging"] = plan_sfx_packaging(job_dir, job, plan, seed)
    plan["packaging_plan_sha256"] = packaging_plan_sha256(plan)
    return plan
