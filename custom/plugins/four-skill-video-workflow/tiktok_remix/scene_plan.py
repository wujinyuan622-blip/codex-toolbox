"""Stage 4 scene-plan validation and job-local publishing."""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Optional, Tuple

from .framework import job_file, load_job, load_skill2_inputs, regular_file, schema_matches, sha256_path, utc_now
from .io import atomic_write_json
from .material_standardizer_v2 import downstream_eligible
from .review import approval_is_current
from .scripts import _read_v2_artifact, _read_v2_object


_PLAN_FIELDS = {"version", "scene_plan_id", "script_id", "script_revision", "target_duration_us", "scenes"}
_SCENE_FIELDS = {
    "scene_id", "segment_id", "fact_refs", "candidate_id", "source_id", "source_range", "timeline_range",
    "visible_action", "sound_anchor", "transition", "keyframes", "effects", "stickers", "voice_delivery",
    "compliance_risks", "emotional_rhythm",
}
_OPTIONAL_SCENE_FIELDS = {"speed"}


def build_semantic_beats(script: dict) -> list[dict]:
    """Split approved narration into 12-18 contiguous, word-exact visual beats."""
    segments = script.get("segments", [])
    if not isinstance(segments, list) or not segments:
        raise ValueError("script segments are required")
    target_count = min(18, max(12, len(segments) * 3))
    word_counts = [len(str(segment.get("text", "")).split()) for segment in segments]
    if sum(word_counts) < target_count or any(count == 0 for count in word_counts):
        raise ValueError("script cannot support 12 semantic beats")
    counts = [1] * len(segments)
    while sum(counts) < target_count:
        index = max((item for item in range(len(segments)) if counts[item] < word_counts[item]), key=lambda item: word_counts[item] / counts[item])
        counts[index] += 1
    beats, timeline_cursor, beat_index = [], 0, 1
    for segment, count in zip(segments, counts):
        words = segment["text"].split()
        role = segment["role"]
        shot_scales = ["close", "macro"] if segment["material_category"] in {"Product", "Demo"} else ["medium", "close"]
        action_stages = ["process", "completion"] if role in {"Demo", "Result"} else ["start", "process"] if role in {"Hook", "Problem"} else ["static"]
        word_cursor = 0
        segment_duration = segment["target_duration_us"]
        for part in range(count):
            word_end = round(len(words) * (part + 1) / count)
            phrase = " ".join(words[word_cursor:word_end])
            word_cursor = word_end
            end_us = timeline_cursor + round(segment_duration * (part + 1) / count)
            start_us = timeline_cursor + round(segment_duration * part / count)
            beats.append({
                "beat_id": f"beat_{beat_index:03d}", "segment_id": segment["segment_id"],
                "role": role, "material_category": segment["material_category"],
                "spoken_phrase": phrase, "timeline_range": {"start_us": start_us, "end_us": end_us},
                "narrative_task": segment["visual_requirement"],
                "emotional_task": segment["role"].casefold(),
                "must_show": [segment["visual_requirement"]],
                "forbidden_visuals": ["wrong product", "unrelated action"],
                "readability": {
                    "product_required": segment["material_category"] in {"Product", "Demo"},
                    "brand_required": segment["role"] == "Product",
                    "product_name_required": segment["role"] == "Product",
                },
                "shot_requirements": {"shot_scales": shot_scales, "action_stages": action_stages, "continuity": "support the adjacent spoken phrase"},
                "fact_refs": list(segment.get("fact_refs", [])),
            })
            beat_index += 1
        timeline_cursor += segment_duration
    if beats[-1]["timeline_range"]["end_us"] != script.get("target_duration_us"):
        raise ValueError("script segment durations do not match target")
    return beats


def _matching_entries(beat: dict, inputs: dict) -> list[dict]:
    category = beat["material_category"]
    matches = []
    for entry in inputs["artifacts"]["purpose_match_index"]["entries"]:
        facets = entry["facets"]
        if entry.get("visually_qualified") is not True:
            continue
        if category != facets.get("primary_use") and category not in facets.get("secondary_uses", []):
            continue
        if category in {"Product", "Demo"} and facets.get("identity_status") != "target":
            continue
        matches.append(entry)
    if len(matches) < 2:
        seen = {entry["candidate_id"] for entry in matches}
        for entry in inputs["artifacts"]["purpose_match_index"]["entries"]:
            if len(matches) >= 3:
                break
            if entry.get("visually_qualified") is not True or entry["candidate_id"] in seen:
                continue
            if category in {"Product", "Demo"} and entry["facets"].get("identity_status") != "target":
                continue
            matches.append(entry)
    return matches


def _skill1_conflicts(entry: dict, shot: dict) -> list[tuple[str, object, object]]:
    """Return only direct contradictions between Skill 1's index and shot observation."""
    facets, identity, visual = entry["facets"], shot.get("product_identity", {}), shot.get("visual", {})
    conflicts = []
    for field, expected, observed in (
        ("product_identity", facets.get("identity_status"), identity.get("status")),
        ("action_stage", facets.get("action_stage"), visual.get("action_stage")),
        ("brand_readable", facets.get("brand_readable"), identity.get("brand_readable")),
        ("product_name_readable", facets.get("product_name_readable"), identity.get("product_name_readable")),
        ("source_range", (entry.get("start_us"), entry.get("end_us")), (shot.get("start_us"), shot.get("end_us"))),
    ):
        if expected is not None and observed is not None and expected != observed:
            conflicts.append((field, expected, observed))
    for field in ("actions", "body_parts"):
        expected, observed = set(facets.get(field, [])), set(visual.get(field, []))
        if expected and observed and expected.isdisjoint(observed):
            conflicts.append((field, sorted(expected), sorted(observed)))
    return conflicts


def _visual_review(entry: dict, shot: dict) -> dict:
    identity = shot.get("product_identity", {})
    visual = shot.get("visual", {})
    overlays = shot.get("text_overlays", {})
    return {
        "status": "metadata_pass_human_gate_required",
        "review_basis": "skill1_precise_shot_observation",
        "actual_actions": list(visual.get("actions", entry["facets"].get("actions", []))),
        "body_parts": list(visual.get("body_parts", entry["facets"].get("body_parts", []))),
        "product_identity": identity.get("status", entry["facets"].get("identity_status")),
        "brand_readable": bool(identity.get("brand_readable", entry["facets"].get("brand_readable"))),
        "product_name_readable": bool(identity.get("product_name_readable", entry["facets"].get("product_name_readable"))),
        "shot_scale": visual.get("shot_scale", entry["facets"].get("shot_scale")),
        "angle": visual.get("angle", entry["facets"].get("angle")),
        "subject_variant": visual.get("subject_variant", entry["facets"].get("subject_variant")),
        "composition": visual.get("composition", "review required"),
        "overlays": overlays,
        "boundary_accurate": shot.get("boundary", {}).get("accurate") is True,
        "previews": shot.get("previews", {}),
        "risks": list(entry.get("mismatch_risks", [])) + list(shot.get("risk", {}).get("reasons", [])),
    }


def _binding(entry: dict, shot: dict, beat: dict, reason: str) -> dict:
    available = entry["end_us"] - entry["start_us"]
    needed = beat["timeline_range"]["end_us"] - beat["timeline_range"]["start_us"]
    source_duration = min(available, needed)
    rate = source_duration / needed
    return {
        "candidate_id": entry["candidate_id"], "source_id": entry["source_id"],
        "source_range": {"start_us": entry["start_us"], "end_us": entry["start_us"] + source_duration},
        "match_reason": reason, "risks": list(entry.get("mismatch_risks", [])),
        "speed": {"mode": "original" if rate == 1 else "retime", "rate": rate, "reason": "fit the semantic beat without trimming the spoken timeline"},
        "visual_review": _visual_review(entry, shot),
    }


def _creative_intent(variant_id: str, scene: dict, beat: dict) -> dict:
    role = beat["role"]
    motion_kind = "push_in" if role in {"Hook", "Product", "CTA"} else "follow" if role == "Demo" else "hold"
    avoid = ["face"] + (["product", "packaging label"] if beat["readability"]["product_required"] else [])
    return {
        "variant_id": variant_id, "scene_id": scene["scene_id"], "beat_id": beat["beat_id"],
        "spoken_phrase": beat["spoken_phrase"], "timeline_range": beat["timeline_range"],
        "motion": {"shot_scale": scene["primary"]["visual_review"]["shot_scale"], "kind": motion_kind, "direction": "toward subject", "subject_anchor": role, "strength": "medium" if role in {"Hook", "CTA"} else "light", "recommended_speed": scene["primary"]["speed"]["rate"], "reason": beat["narrative_task"], "readability_constraint": "keep product and label readable" if beat["readability"]["product_required"] else "keep the action readable"},
        "caption": {"emphasis_words": [beat["spoken_phrase"]], "level": "high" if role in {"Hook", "CTA"} else "medium", "presentation": "spoken_word_highlight", "emotion": beat["emotional_task"], "avoid": avoid},
        "sticker": {"enabled": role in {"Hook", "Problem", "CTA"}, "type": "shopping_cart_prompt" if role == "CTA" else "text_callout", "purpose": beat["narrative_task"], "anchor": role, "trigger_phrase": beat["spoken_phrase"], "entry_direction": "contextual", "strength": "medium", "priority": "high" if role == "CTA" else "normal", "avoid": avoid},
        "effect": {"enabled": True, "purpose": "product focus" if role in {"Product", "Demo"} else "narrative emphasis", "target": role, "trigger": beat["spoken_phrase"], "strength": "light", "rhythm": "speech_sync", "allowed": ["local highlight", "speed change"], "forbidden": ["heavy blur", "unreadable flash"], "readability_constraint": "preserve subject detail"},
        "sfx": {"enabled": role in {"Hook", "Demo", "CTA"}, "event_type": "click" if role == "CTA" else "whoosh", "visual_event": beat["narrative_task"], "spoken_phrase": beat["spoken_phrase"], "relative_point": "action_start", "energy": "medium", "physical_sync": role == "Demo", "avoid_voice_emphasis": True, "merge_with_transition": role != "Demo"},
        "transition": {"purpose": "connect adjacent semantic beats", "semantic_relation": "continuation", "preference": "action_match" if role == "Demo" else "hard_cut", "strength": "light", "speed": "fast", "sfx_required": role in {"Hook", "CTA"}},
        "avoid": avoid, "emotional_rhythm": beat["emotional_task"], "visual_priority": "product_readability" if beat["readability"]["product_required"] else "action_clarity",
    }


def build_formal_scene_artifacts(script: dict, inputs: dict, *, job_id: str, variant_count: int, generated_at: str) -> dict:
    """Build globally de-duplicated formal Stage 4 siblings from current Skill 1 indexes."""
    beats = build_semantic_beats(script)
    shots = {shot["candidate_id"]: shot for shot in inputs["artifacts"]["shot_manifest"]["shots"]}
    conflicts, feedback = set(), []
    for entry in inputs["artifacts"]["purpose_match_index"]["entries"]:
        shot = shots.get(entry["candidate_id"], {})
        for field, expected, observed in _skill1_conflicts(entry, shot):
            conflicts.add(entry["candidate_id"])
            feedback.append({
                "feedback_id": f"feedback_{len(feedback) + 1:03d}", "candidate_id": entry["candidate_id"],
                "kind": "skill1_label_error", "field": field,
                "observed": str(observed), "expected": str(expected),
                "evidence": [value for value in shot.get("previews", {}).values() if isinstance(value, str)],
                "recommendation": "recheck this field in the next Skill 1 revision; current Job excludes the candidate",
            })
    exact_usage, source_usage = Counter(), Counter()
    variants, intents, matches = [], [], []
    for variant_index in range(1, variant_count + 1):
        variant_id, scenes = f"video_{variant_index:03d}", []
        for scene_index, beat in enumerate(beats, 1):
            pools = [pool for pool in inputs["artifacts"]["replacement_pools"].get("pools", []) if pool.get("semantic_key", {}).get("primary_use") == beat["material_category"]]
            pool_ids = {candidate.get("candidate_id") for pool in pools for candidate in pool.get("candidates", [])}
            candidates = [entry for entry in _matching_entries(beat, inputs) if entry["candidate_id"] not in conflicts]
            if not candidates:
                raise ValueError(f"no qualified primary for {beat['beat_id']}")
            needed = beat["timeline_range"]["end_us"] - beat["timeline_range"]["start_us"]
            candidates.sort(key=lambda entry: (
                exact_usage[(entry["source_id"], entry["start_us"], min(entry["end_us"], entry["start_us"] + needed))],
                source_usage[entry["source_id"]], entry["facets"].get("shot_scale") not in beat["shot_requirements"]["shot_scales"],
                entry["facets"].get("action_stage") not in beat["shot_requirements"]["action_stages"], entry["candidate_id"] not in pool_ids, entry["candidate_id"],
            ))
            primary_entry = candidates[0]
            primary = _binding(primary_entry, shots.get(primary_entry["candidate_id"], {}), beat, "full qualified semantic pool ranked by global reuse")
            exact_key = (primary["source_id"], primary["source_range"]["start_us"], primary["source_range"]["end_us"])
            exact_usage[exact_key] += 1
            source_usage[primary_entry["source_id"]] += 1
            backups = [
                _binding(entry, shots.get(entry["candidate_id"], {}), beat, "same-context replacement pool fallback")
                for entry in candidates[1:3]
            ]
            if not backups:
                raise ValueError(f"no qualified backup for {beat['beat_id']}")
            scene = {
                "scene_id": f"{variant_id}_scene_{scene_index:03d}", "beat_id": beat["beat_id"],
                "segment_id": beat["segment_id"], "role": beat["role"],
                "spoken_phrase": beat["spoken_phrase"], "timeline_range": beat["timeline_range"],
                "primary": primary, "backups": backups,
            }
            scenes.append(scene)
            matches.append({"variant_id": variant_id, "scene_id": scene["scene_id"], "beat_id": beat["beat_id"], "query": {"primary_use": beat["material_category"], "must_show": beat["must_show"], "shot_requirements": beat["shot_requirements"]}, "pool_traversed": ", ".join([*(pool["pool_id"] for pool in pools), "all_visually_qualified_entries"]), "primary": primary, "backups": backups})
            intents.append(_creative_intent(variant_id, scene, beat))
        problem_scenes = [scene for scene in scenes if scene["role"] in {"Hook", "Problem"}]
        product_scenes = [scene for scene in scenes if scene["role"] == "Product"]
        demo_scenes = [scene for scene in scenes if scene["role"] == "Demo"]
        variants.append({"variant_id": variant_id, "visual_route": {
            "pain_focus": sorted({part for scene in problem_scenes for part in scene["primary"]["visual_review"]["body_parts"]}),
            "person_route": sorted({scene["primary"]["visual_review"]["subject_variant"] for scene in scenes}),
            "product_route": [f'{scene["primary"]["candidate_id"]}:{scene["primary"]["visual_review"]["shot_scale"]}:{scene["primary"]["visual_review"]["angle"]}' for scene in product_scenes],
            "demo_route": sorted({action for scene in demo_scenes for action in scene["primary"]["visual_review"]["actual_actions"]}),
        }, "scenes": scenes})
    input_refs = [
        {"ref_type": "artifact", "ref_id": "script", "revision": script["revision"]},
        {"ref_type": "artifact", "ref_id": "materials", "revision": inputs["artifacts"]["materials"]["revision"]},
        {"ref_type": "artifact", "ref_id": "product_facts_ref", "revision": inputs["artifacts"]["product_facts_ref"]["revision"]},
    ]
    envelope = {"schema_version": "1.0.0", "job_id": job_id, "revision": 1, "generated_at": generated_at, "produced_by": {"stage": "04_scene_plan", "module": "tiktok-script-builder", "version": "2.1.0"}, "input_refs": input_refs, "extensions": {}, "version": "1.0"}
    exact_reuse = sum(count - 1 for count in exact_usage.values() if count > 1)
    artifacts = {
        "variant_scene_plans": {**envelope, "artifact_id": "variant_scene_plans", "script_id": script["script_id"], "script_revision": script["revision"], "variant_count": variant_count, "semantic_beats": beats, "variants": variants},
        "creative_intent": {**envelope, "artifact_id": "creative_intent", "script_id": script["script_id"], "script_revision": script["revision"], "intents": intents},
        "material_matching": {**envelope, "artifact_id": "material_matching", "script_id": script["script_id"], "script_revision": script["revision"], "matches": matches},
        "skill1_feedback": {**envelope, "artifact_id": "skill1_feedback", "skill1_revision": inputs["handoff"]["revision"], "items": feedback},
        "reuse_report": {**envelope, "artifact_id": "reuse_report", "variant_count": variant_count, "binding_count": len(matches), "unique_exact_range_count": len(exact_usage), "unique_candidate_count": len({match["primary"]["candidate_id"] for match in matches}), "unique_source_count": len(source_usage), "exact_range_reuse_count": exact_reuse, "controlled_reuse": [{"source_id": source, "usage_count": count, "reason": "qualified pool exhausted"} for source, count in sorted(source_usage.items()) if count > 1]},
    }
    return artifacts


def validate_formal_scene_artifacts(artifacts: dict, script: dict, inputs: dict) -> list[str]:
    """Fail closed when sibling Stage 4 artifacts disagree or are incomplete."""
    issues = []
    variant_artifact = artifacts.get("variant_scene_plans", {})
    variants = variant_artifact.get("variants", [])
    beats = {item.get("beat_id"): item for item in variant_artifact.get("semantic_beats", []) if isinstance(item, dict)}
    intents = {(item.get("variant_id"), item.get("scene_id"), item.get("beat_id")): item for item in artifacts.get("creative_intent", {}).get("intents", []) if isinstance(item, dict)}
    match_keys = {(item.get("variant_id"), item.get("scene_id"), item.get("beat_id")) for item in artifacts.get("material_matching", {}).get("matches", []) if isinstance(item, dict)}
    catalog = {entry["candidate_id"]: entry for entry in inputs["artifacts"]["purpose_match_index"]["entries"] if entry.get("visually_qualified") is True}
    exact, scene_ids = Counter(), set()
    required_intent = {"motion", "caption", "sticker", "effect", "sfx", "transition", "avoid", "emotional_rhythm", "visual_priority"}
    for variant in variants:
        for scene in variant.get("scenes", []):
            key = (variant.get("variant_id"), scene.get("scene_id"), scene.get("beat_id"))
            if key not in intents:
                issues.append(f"missing creative intent: {key}")
            elif required_intent - set(intents[key]):
                issues.append(f"incomplete creative intent: {key}")
            if key not in match_keys:
                issues.append(f"missing material matching: {key}")
            if scene.get("scene_id") in scene_ids:
                issues.append(f"duplicate scene_id: {scene.get('scene_id')}")
            scene_ids.add(scene.get("scene_id"))
            beat = beats.get(scene.get("beat_id"))
            if beat is None or scene.get("segment_id") != beat.get("segment_id") or scene.get("spoken_phrase") != beat.get("spoken_phrase") or scene.get("timeline_range") != beat.get("timeline_range"):
                issues.append(f"semantic beat binding mismatch: {key}")
            primary, backups = scene.get("primary", {}), scene.get("backups", [])
            if not backups:
                issues.append(f"missing backup: {key}")
            bindings = [("primary", primary)] + [(f"backup {backup_index}", item) for backup_index, item in enumerate(backups, 1)]
            for position, binding in bindings:
                entry = catalog.get(binding.get("candidate_id"))
                if entry is None or binding.get("source_id") != (entry or {}).get("source_id"):
                    issues.append(f"invalid {position} binding: {key}")
                source_range = binding.get("source_range", {})
                if entry is not None and (
                    source_range.get("start_us", -1) < entry["start_us"]
                    or source_range.get("end_us", entry["end_us"] + 1) > entry["end_us"]
                    or source_range.get("end_us", 0) <= source_range.get("start_us", 0)
                ):
                    issues.append(f"{position} source range exceeds qualified candidate: {key}")
                review = binding.get("visual_review", {})
                if scene.get("role") in {"Product", "Demo"} and review.get("product_identity") != "target":
                    issues.append(f"{position} product identity mismatch: {key}")
                if set(review.get("previews", {})) < {"first_frame", "middle_frame", "last_frame", "short_preview"}:
                    issues.append(f"{position} preview evidence is incomplete: {key}")
                speed = binding.get("speed", {})
                rate = speed.get("rate") if isinstance(speed, dict) else None
                timeline = scene.get("timeline_range", {})
                if not isinstance(rate, (int, float)) or isinstance(rate, bool) or rate <= 0:
                    issues.append(f"{position} speed is invalid: {key}")
                elif all(isinstance(value, int) for value in (source_range.get("start_us"), source_range.get("end_us"), timeline.get("start_us"), timeline.get("end_us"))) and abs((source_range["end_us"] - source_range["start_us"]) / rate - (timeline["end_us"] - timeline["start_us"])) > 1:
                    issues.append(f"{position} speed does not fit timeline: {key}")
            source_range = primary.get("source_range", {})
            exact[(primary.get("source_id"), source_range.get("start_us"), source_range.get("end_us"))] += 1
    computed = sum(count - 1 for count in exact.values() if count > 1)
    if artifacts.get("reuse_report", {}).get("exact_range_reuse_count") != computed:
        issues.append("reuse report does not match formal bindings")
    if variant_artifact.get("variant_count") != len(variants):
        issues.append("variant_count does not match formal variants")
    if any(artifact.get("script_revision") not in {None, script.get("revision")} for artifact in artifacts.values()):
        issues.append("script revision mismatch across formal scene artifacts")
    expected_refs = {
        ("script", script.get("revision")),
        ("materials", inputs["artifacts"]["materials"].get("revision")),
        ("product_facts_ref", inputs["artifacts"]["product_facts_ref"].get("revision")),
    }
    for artifact_id, artifact in artifacts.items():
        actual_refs = {(ref.get("ref_id"), ref.get("revision")) for ref in artifact.get("input_refs", []) if isinstance(ref, dict)}
        if actual_refs != expected_refs:
            issues.append(f"input refs mismatch: {artifact_id}")
    return issues


def load_skill4_handoff(job_dir: Path) -> dict:
    """Load the current, approved Skill 2 scene package without reinterpreting it."""
    job_dir = Path(job_dir)
    if not approval_is_current(job_dir, "gate_03"):
        raise ValueError("gate_03 approval is not current")
    job = load_job(job_dir)
    inputs = load_skill2_inputs(job_dir, job)
    script = _read_v2_artifact(job_dir, "artifacts/03_script/script.json", "script.schema.json", "script", job["job_id"])
    schemas = {
        "scene_plan": "scene-plan.schema.json",
        "variant_scene_plans": "variant-scene-plans.schema.json",
        "creative_intent": "creative-intent.schema.json",
        "material_matching": "material-matching.schema.json",
        "skill1_feedback": "skill1-feedback.schema.json",
        "reuse_report": "reuse-report.schema.json",
    }
    loaded = {
        artifact_id: _read_v2_artifact(job_dir, f"artifacts/04_scene_plan/{artifact_id}.json", schema, artifact_id, job["job_id"])
        for artifact_id, schema in schemas.items()
    }
    revisions = {artifact.get("revision") for artifact in loaded.values()}
    if len(revisions) != 1:
        raise ValueError("Skill 2 scene package revision mismatch")
    baseline_issues = validate_scene_plan(job_dir, {field: loaded["scene_plan"].get(field) for field in _PLAN_FIELDS})
    if baseline_issues:
        raise ValueError("; ".join(baseline_issues))
    issues = validate_formal_scene_artifacts({key: value for key, value in loaded.items() if key != "scene_plan"}, script, inputs)
    if issues:
        raise ValueError("; ".join(issues))
    return loaded


def _input_ids(job_dir: Path, name: str, key: str) -> set[str]:
    try:
        payload = json.loads(regular_file(job_file(job_dir, f"inputs/{name}"), name).read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid {name}") from error
    values = payload.get(key) if isinstance(payload, dict) else None
    return {item.get("source_id" if key == "sources" else "reference_id") for item in values if isinstance(item, dict) and isinstance(item.get("source_id" if key == "sources" else "reference_id"), str)} if isinstance(values, list) else set()


def _range(value, label: str, issues: list[str]) -> Optional[Tuple[int, int]]:
    if not isinstance(value, dict) or set(value) != {"start_us", "end_us"}:
        issues.append(f"{label} is required")
        return None
    start, end = value.get("start_us"), value.get("end_us")
    if any(isinstance(item, bool) or not isinstance(item, int) for item in (start, end)):
        issues.append(f"{label} must use integer microseconds")
        return None
    if start < 0 or end <= start:
        issues.append(f"{label} is invalid")
        return None
    return start, end


def _required_text(scene: dict, field: str, label: str, issues: list[str]) -> None:
    if not isinstance(scene.get(field), str) or not scene[field].strip():
        issues.append(f"{label}: missing {field}")


def validate_scene_plan(job_dir: Path, plan: dict) -> list[str]:
    """Return issue strings for exact scene-to-script, source, and sound bindings."""
    job_dir = Path(job_dir)
    job = load_job(job_dir)
    materials = _read_v2_artifact(job_dir, "artifacts/01_research/materials.json", "materials-v2.schema.json", "materials", job["job_id"])
    script = _read_v2_artifact(job_dir, "artifacts/03_script/script.json", "script.schema.json", "script", job["job_id"])
    formal_candidate_ids = None
    if job_file(job_dir, "inputs/skill1-input.json").is_file():
        formal_inputs = load_skill2_inputs(job_dir, job)
        formal_candidate_ids = {
            entry["candidate_id"]
            for entry in formal_inputs["artifacts"]["purpose_match_index"]["entries"]
            if entry.get("visually_qualified") is True
        }
    production_ids = _input_ids(job_dir, "manifest.json", "sources")
    reference_ids = _input_ids(job_dir, "references.json", "references")
    if not isinstance(plan, dict):
        return ["scene plan must be an object"]
    issues = []
    unknown = set(plan) - _PLAN_FIELDS
    if unknown:
        issues.append(f"unknown scene plan field: {sorted(unknown)[0]}")
    if plan.get("version") != "1.0":
        issues.append("scene plan version is invalid")
    if not re.fullmatch(r"scene_plan_[0-9]{3}", str(plan.get("scene_plan_id", ""))):
        issues.append("scene_plan_id is invalid")
    if plan.get("script_id") != script.get("script_id"):
        issues.append("script_id does not match script")
    script_revision = plan.get("script_revision")
    if isinstance(script_revision, bool) or not isinstance(script_revision, int) or script_revision < 1:
        issues.append("script_revision must be a positive integer")
    elif script_revision != script.get("revision"):
        issues.append("script_revision does not match current script")
    target = plan.get("target_duration_us")
    if isinstance(target, bool) or not isinstance(target, int) or target != script.get("target_duration_us"):
        issues.append("target duration does not match script")
    scenes = plan.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        return issues + ["scenes must be a non-empty list"]
    candidates = {item.get("candidate_id"): item for item in materials.get("candidates", []) if isinstance(item, dict)}
    segments = {item.get("segment_id"): item for item in script.get("segments", []) if isinstance(item, dict)}
    material_refs = [item for item in script.get("input_refs", []) if isinstance(item, dict) and item.get("ref_id") == "materials"]
    if len(material_refs) != 1 or material_refs[0].get("revision") != materials.get("revision"):
        issues.append("script input materials revision does not match current materials")
    scene_ids, segment_duration, cursor = set(), {}, 0
    for index, scene in enumerate(scenes, 1):
        label = scene.get("scene_id") if isinstance(scene, dict) and isinstance(scene.get("scene_id"), str) else f"scene {index}"
        if not isinstance(scene, dict):
            issues.append(f"{label}: scene must be an object")
            continue
        unknown = set(scene) - _SCENE_FIELDS - _OPTIONAL_SCENE_FIELDS
        if unknown:
            issues.append(f"{label}: unknown scene field: {sorted(unknown)[0]}")
        for field in _SCENE_FIELDS - set(scene):
            issues.append(f"{label}: missing {field}")
        if not re.fullmatch(r"scene_[0-9]{3}", str(scene.get("scene_id", ""))):
            issues.append(f"{label}: scene_id is invalid")
        elif label in scene_ids:
            issues.append(f"{label}: duplicate scene_id")
        else:
            scene_ids.add(label)
        segment = segments.get(scene.get("segment_id"))
        if segment is None:
            issues.append(f"{label}: unknown script segment")
        elif scene.get("fact_refs") != segment.get("fact_refs"):
            issues.append(f"{label}: fact_refs do not match script segment")
        candidate = candidates.get(scene.get("candidate_id"))
        if candidate is None:
            issues.append(f"{label}: unknown production candidate")
        elif formal_candidate_ids is not None and scene.get("candidate_id") not in formal_candidate_ids:
            issues.append(f"{label}: candidate is not production eligible")
        elif formal_candidate_ids is None and not downstream_eligible(candidate):
            issues.append(f"{label}: candidate is not production eligible")
        source_id = scene.get("source_id")
        if source_id in reference_ids:
            issues.append(f"{label}: reference source is not production eligible")
        elif source_id not in production_ids:
            issues.append(f"{label}: source is not production eligible")
        if candidate is not None and source_id != candidate.get("source_id"):
            issues.append(f"{label}: source_id does not match candidate")
        source_range = _range(scene.get("source_range"), f"{label}: source_range", issues)
        timeline_range = _range(scene.get("timeline_range"), f"{label}: timeline_range", issues)
        if source_range and candidate is not None and (source_range[0] < candidate.get("start_us", 0) or source_range[1] > candidate.get("end_us", 0)):
            issues.append(f"{label}: source_range exceeds candidate")
        if timeline_range:
            if timeline_range[0] != cursor:
                issues.append(f"{label}: timeline is not contiguous")
            cursor = timeline_range[1]
            if segment is not None:
                segment_duration[scene.get("segment_id")] = segment_duration.get(scene.get("segment_id"), 0) + timeline_range[1] - timeline_range[0]
        speed = scene.get("speed")
        if speed is not None and (
            not isinstance(speed, dict) or set(speed) != {"mode", "rate", "reason"}
            or speed.get("mode") not in {"original", "retime"}
            or isinstance(speed.get("rate"), bool) or not isinstance(speed.get("rate"), (int, float)) or speed["rate"] <= 0
            or not isinstance(speed.get("reason"), str) or not speed["reason"].strip()
        ):
            issues.append(f"{label}: speed is invalid")
        if source_range and timeline_range:
            source_duration = source_range[1] - source_range[0]
            timeline_duration = timeline_range[1] - timeline_range[0]
            if speed is None and source_duration != timeline_duration:
                issues.append(f"{label}: source_range duration does not match timeline without speed")
            elif isinstance(speed, dict) and isinstance(speed.get("rate"), (int, float)) and not isinstance(speed.get("rate"), bool) and abs(source_duration / speed["rate"] - timeline_duration) > 1:
                issues.append(f"{label}: speed does not map source duration to timeline")
        _required_text(scene, "visible_action", label, issues)
        anchor = scene.get("sound_anchor")
        if isinstance(anchor, dict):
            if set(anchor) != {"kind", "cue", "at_us"} or anchor.get("kind") not in {"BGM", "SFX", "AMBIENCE", "VOICE"} or not isinstance(anchor.get("cue"), str) or not anchor["cue"].strip() or isinstance(anchor.get("at_us"), bool) or not isinstance(anchor.get("at_us"), int):
                issues.append(f"{label}: sound_anchor is invalid")
        elif "sound_anchor" in scene:
            issues.append(f"{label}: sound_anchor is invalid")
        if timeline_range and isinstance(anchor, dict) and isinstance(anchor.get("at_us"), int) and not isinstance(anchor.get("at_us"), bool) and not timeline_range[0] <= anchor["at_us"] < timeline_range[1]:
            issues.append(f"{label}: sound_anchor.at_us is outside timeline_range")
        transition = scene.get("transition")
        if not isinstance(transition, dict) or set(transition) != {"in", "out"} or any(not isinstance(transition.get(key), str) or not transition[key].strip() for key in ("in", "out")):
            issues.append(f"{label}: transition is invalid")
        for field in ("keyframes", "effects", "stickers", "compliance_risks"):
            if not isinstance(scene.get(field), list):
                issues.append(f"{label}: {field} must be a list")
        if timeline_range:
            for keyframe in scene.get("keyframes", []):
                if isinstance(keyframe, dict) and isinstance(keyframe.get("at_us"), int) and not isinstance(keyframe.get("at_us"), bool) and not timeline_range[0] <= keyframe["at_us"] < timeline_range[1]:
                    issues.append(f"{label}: keyframe at_us is outside timeline_range")
            for sticker in scene.get("stickers", []):
                if isinstance(sticker, dict) and all(isinstance(sticker.get(key), int) and not isinstance(sticker.get(key), bool) for key in ("at_us", "duration_us")) and not (timeline_range[0] <= sticker["at_us"] < timeline_range[1] and sticker["at_us"] + sticker["duration_us"] <= timeline_range[1]):
                    issues.append(f"{label}: sticker range exceeds timeline_range")
        delivery = scene.get("voice_delivery")
        if not isinstance(delivery, dict) or set(delivery) != {"pace", "emotion", "emphasis"} or any(not isinstance(delivery.get(key), str) or not delivery[key].strip() for key in ("pace", "emotion", "emphasis")):
            issues.append(f"{label}: voice_delivery is invalid")
        _required_text(scene, "emotional_rhythm", label, issues)
    if cursor != target:
        issues.append("timeline duration does not match target")
    for segment_id, segment in segments.items():
        if segment_duration.get(segment_id) != segment.get("target_duration_us"):
            issues.append(f"{segment_id}: timeline duration does not match script segment")
    return issues


def run_scene_plan_stage(job_dir: Path) -> dict:
    """Validate and atomically publish the job-local Stage 4 candidate."""
    job_dir = Path(job_dir)
    if not approval_is_current(job_dir, "gate_02"):
        raise ValueError("gate_02 approval is not current")
    job = load_job(job_dir)
    formal = job_file(job_dir, "inputs/skill1-input.json").is_file()
    script = _read_v2_artifact(job_dir, "artifacts/03_script/script.json", "script.schema.json", "script", job["job_id"])
    formal_artifacts = None
    if formal:
        formal_inputs = load_skill2_inputs(job_dir, job)
        formal_artifacts = build_formal_scene_artifacts(
            script, formal_inputs, job_id=job["job_id"],
            variant_count=job["variant_count"], generated_at=utc_now(),
        )
        formal_issues = validate_formal_scene_artifacts(formal_artifacts, script, formal_inputs)
        if formal_issues:
            raise ValueError("; ".join(formal_issues))
        beats = {beat["beat_id"]: beat for beat in formal_artifacts["variant_scene_plans"]["semantic_beats"]}
        first_variant = formal_artifacts["variant_scene_plans"]["variants"][0]
        candidate = {
            "version": "1.0", "scene_plan_id": "scene_plan_001",
            "script_id": script["script_id"], "script_revision": script["revision"],
            "target_duration_us": script["target_duration_us"],
            "scenes": [{
                "scene_id": f"scene_{index:03d}", "segment_id": scene["segment_id"],
                "fact_refs": beats[scene["beat_id"]]["fact_refs"],
                "candidate_id": scene["primary"]["candidate_id"], "source_id": scene["primary"]["source_id"],
                "source_range": scene["primary"]["source_range"], "timeline_range": scene["timeline_range"],
                "visible_action": beats[scene["beat_id"]]["narrative_task"],
                "sound_anchor": {"kind": "SFX" if scene["role"] in {"Hook", "Demo", "CTA"} else "VOICE", "cue": scene["spoken_phrase"], "at_us": scene["timeline_range"]["start_us"]},
                "transition": {"in": "hard cut", "out": "semantic continuation"},
                "keyframes": [], "effects": [], "stickers": [],
                "voice_delivery": {"pace": "speech aligned", "emotion": beats[scene["beat_id"]]["emotional_task"], "emphasis": scene["spoken_phrase"]},
                "compliance_risks": scene["primary"]["risks"],
                "emotional_rhythm": beats[scene["beat_id"]]["emotional_task"],
                "speed": scene["primary"]["speed"],
            } for index, scene in enumerate(first_variant["scenes"], 1)],
        }
    else:
        candidate = _read_v2_object(job_file(job_dir, "inputs/scene_plan.json"), "scene_plan.json")
    issues = validate_scene_plan(job_dir, candidate)
    if issues:
        raise ValueError("; ".join(issues))
    output_path = job_file(job_dir, "artifacts/04_scene_plan/scene_plan.json")
    revision = int(_read_v2_object(output_path, "scene plan artifact").get("revision", 0)) + 1 if output_path.exists() else 1
    materials = _read_v2_artifact(job_dir, "artifacts/01_research/materials.json", "materials-v2.schema.json", "materials", job["job_id"])
    artifact = {
        "schema_version": "1.0.0", "artifact_id": "scene_plan", "job_id": job["job_id"], "revision": revision, "generated_at": utc_now(),
        "produced_by": {"stage": "04_scene_plan", "module": "tiktok-script-builder", "version": "2.1.0" if formal else "2.0.0"},
        "input_refs": [{"ref_type": "artifact", "ref_id": "materials", "revision": materials["revision"]}, {"ref_type": "artifact", "ref_id": "script", "revision": script["revision"]}], "extensions": {}, **candidate,
    }
    schema_path = Path(__file__).parents[1] / "schemas/scene-plan.schema.json"
    schema = _read_v2_object(schema_path, "scene plan schema")
    if not schema_matches(artifact, schema):
        raise ValueError("schema validation failed: scene-plan.schema.json")
    staged_schema = job_file(job_dir, "artifacts/04_scene_plan/schemas/scene-plan.schema.json")
    atomic_write_json(staged_schema, schema)
    atomic_write_json(output_path, artifact)
    outputs = [{"artifact_id": "scene_plan", "revision": revision, "path": "artifacts/04_scene_plan/scene_plan.json", "sha256": sha256_path(output_path)}]
    staged = [(outputs[0], staged_schema)]
    if formal_artifacts:
        for artifact_id, payload in formal_artifacts.items():
            payload["revision"] = revision
            schema_name = artifact_id.replace("_", "-") + ".schema.json"
            sibling_schema = _read_v2_object(Path(__file__).parents[1] / "schemas" / schema_name, schema_name)
            if not schema_matches(payload, sibling_schema):
                raise ValueError(f"schema validation failed: {schema_name}")
            sibling_path = job_file(job_dir, f"artifacts/04_scene_plan/{artifact_id}.json")
            sibling_schema_path = job_file(job_dir, f"artifacts/04_scene_plan/schemas/{schema_name}")
            atomic_write_json(sibling_schema_path, sibling_schema)
            atomic_write_json(sibling_path, payload)
            output = {"artifact_id": artifact_id, "revision": revision, "path": f"artifacts/04_scene_plan/{artifact_id}.json", "sha256": sha256_path(sibling_path)}
            outputs.append(output)
            staged.append((output, sibling_schema_path))
    report_path = job_file(job_dir, "reviews/gate_03/04_scene_plan.validation.json")
    report = {"stage_id": "04_scene_plan", "status": "passed", "outputs": [{"path": output["path"], "sha256": output["sha256"], "schema_path": f"artifacts/04_scene_plan/schemas/{schema_path.name}", "schema_sha256": sha256_path(schema_path), "media": "not_applicable"} for output, schema_path in staged]}
    atomic_write_json(report_path, report)
    return {"status": "completed", "outputs": outputs, "validation": {"status": "passed", "report_path": "reviews/gate_03/04_scene_plan.validation.json", "report_sha256": sha256_path(report_path)}}
