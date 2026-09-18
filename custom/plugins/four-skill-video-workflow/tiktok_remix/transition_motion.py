import copy
import hashlib
import json
import random
from pathlib import Path

from .framework import job_file, regular_file, schema_matches, sha256_path


TRANSITION_CATALOG_PATH = Path(__file__).parents[1] / "skills" / "tiktok-smart-remixer" / "assets" / "transition-presets" / "catalog.json"
TRANSITION_OBSERVATIONS_RELATIVE = "artifacts/07_compose/transition_observations.json"
_SCHEMA_PATH = Path(__file__).parents[1] / "schemas" / "transition-preset-catalog.schema.json"
_OBSERVATION_SCHEMA_PATH = Path(__file__).parents[1] / "schemas" / "transition-observations.schema.json"
_PRESET_IDS = {
    "opening.focus_reveal", "cut.hard", "cut.directional_whip", "cut.flash_white",
    "cut.dip_black", "cut.soft_dissolve", "cut.radial_burst", "cut.spin",
    "cut.brush_wipe", "cut.diagonal_wipe", "cut.radial_zoom",
}
_RENDERERS = {
    "focus_reveal", "none", "directional_whip", "flash_white", "dip_black",
    "soft_dissolve", "radial_burst", "spin", "brush_wipe", "diagonal_wipe",
    "radial_zoom",
}


def load_transition_catalog(source: Path | dict = TRANSITION_CATALOG_PATH) -> dict:
    try:
        payload = (
            copy.deepcopy(source)
            if isinstance(source, dict)
            else json.loads(Path(source).read_text(encoding="utf-8"))
        )
        presets = payload["presets"]
        preset_ids = [preset["preset_id"] for preset in presets]
        if len(preset_ids) != len(set(preset_ids)):
            raise ValueError("duplicate preset")
        if any(preset.get("renderer") not in _RENDERERS for preset in presets):
            raise ValueError("invalid renderer")
        schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
        if not schema_matches(payload, schema):
            raise ValueError("invalid transition preset catalog")
        if set(preset_ids) != _PRESET_IDS:
            raise ValueError("invalid preset ids")
        hard_cut = next(preset for preset in presets if preset["preset_id"] == "cut.hard")
        if (
            hard_cut["renderer"], hard_cut["render_mode"], hard_cut["duration_us"]
        ) != ("none", "hard_cut", {"min": 0, "preferred": 0, "max": 0}):
            raise ValueError("invalid cut.hard contract")
        if any(
            preset["duration_us"]["min"] > preset["duration_us"]["preferred"]
            or preset["duration_us"]["preferred"] > preset["duration_us"]["max"]
            for preset in presets
        ):
            raise ValueError("invalid duration")
        if any(
            fallback_id not in _PRESET_IDS
            for preset in presets
            for fallback_id in preset["fallback_ids"]
        ):
            raise ValueError("invalid fallback")
        if any(
            preset["preset_id"].startswith("opening.") and preset["event_types"] != ["opening"]
            for preset in presets
        ):
            raise ValueError("opening preset cannot be used for cuts")
    except ValueError:
        raise
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        raise ValueError("invalid transition preset catalog") from None
    return copy.deepcopy(payload)


def _observation_schema() -> dict:
    return json.loads(_OBSERVATION_SCHEMA_PATH.read_text(encoding="utf-8"))


def _validated_observations(payload: object) -> dict:
    if not isinstance(payload, dict) or not schema_matches(payload, _observation_schema()):
        raise ValueError("invalid transition observations")
    return payload


def load_transition_observations(job_dir: Path) -> dict:
    try:
        source = regular_file(
            job_file(job_dir, TRANSITION_OBSERVATIONS_RELATIVE),
            "transition observations",
        )
        payload = _validated_observations(json.loads(source.read_text(encoding="utf-8")))
        for observation in payload["observations"]:
            for frame in observation["evidence_frames"]:
                try:
                    path = regular_file(job_file(job_dir, frame["path"]), "observation frame")
                except ValueError as error:
                    raise ValueError("invalid observation path") from error
                if sha256_path(path) != frame["sha256"]:
                    raise ValueError("observation frame hash mismatch")
    except ValueError:
        raise
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        raise ValueError("invalid transition observations") from None
    return copy.deepcopy(payload)


def _formal_anchors(timeline: dict) -> list[dict]:
    try:
        tracks = [track for track in timeline["tracks"] if track["type"] == "video"]
        if len(tracks) != 1 or not isinstance(timeline["duration_us"], int):
            raise ValueError
        segments = sorted(
            tracks[0]["segments"], key=lambda item: item["timeline_range"]["start_us"],
        )
        if not segments:
            raise ValueError
        end = 0
        for segment in segments:
            interval = segment["timeline_range"]
            start, finish = interval["start_us"], interval["end_us"]
            if (not isinstance(segment["segment_id"], str) or not isinstance(start, int)
                    or not isinstance(finish, int) or start != end or finish <= start):
                raise ValueError
            end = finish
        if end != timeline["duration_us"] or len({item["segment_id"] for item in segments}) != len(segments):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError("video timeline must continuously cover duration_us") from None
    anchors = [{
        "event_type": "opening", "anchor_id": "opening_000", "anchor_us": 0,
        "source_segment_ids": [segments[0]["segment_id"]], "first_end_us": segments[0]["timeline_range"]["end_us"],
    }]
    anchors.extend({
        "event_type": "cut", "anchor_id": f"cut_{index:03d}",
        "anchor_us": left["timeline_range"]["end_us"],
        "source_segment_ids": [left["segment_id"], right["segment_id"]],
        "first_end_us": right["timeline_range"]["end_us"],
    } for index, (left, right) in enumerate(zip(segments, segments[1:]), 1))
    return anchors


def _bound_observations(variant_id: str, timeline: dict, observations: object) -> tuple[list[dict], list[dict]]:
    payload = _validated_observations(observations)
    anchors = _formal_anchors(timeline)
    items = payload["observations"]
    if any(item["variant_id"] != variant_id for item in items):
        raise ValueError("foreign transition observation")
    expected = {item["anchor_id"]: item for item in anchors}
    actual_ids = [item["anchor_id"] for item in items]
    if len(actual_ids) != len(set(actual_ids)) or set(actual_ids) != set(expected):
        raise ValueError("transition observations must cover every formal anchor once")
    bound = {item["anchor_id"]: item for item in items}
    for anchor in anchors:
        item = bound[anchor["anchor_id"]]
        if any(item[key] != anchor[key] for key in ("event_type", "anchor_us", "source_segment_ids")):
            raise ValueError("transition observation does not match formal anchor")
    return anchors, [bound[anchor["anchor_id"]] for anchor in anchors]


def _event_seed(seed: int, variant_id: str, anchor_id: str) -> int:
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError("transition seed must be an integer")
    source = f"{seed}:{variant_id}:{anchor_id}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(source).digest()[:8], "big")


def _times(anchor: dict, preset: dict) -> tuple[int, int]:
    duration = preset["duration_us"]["preferred"]
    if anchor["event_type"] == "opening":
        return 0, duration
    if preset["render_mode"] == "dual_shot_blend":
        return anchor["anchor_us"], anchor["anchor_us"] + duration
    return anchor["anchor_us"] - duration, anchor["anchor_us"]


def _eligible(anchor: dict, observation: dict, preset: dict, duration_us: int) -> bool:
    if preset["preset_id"] == "cut.hard":
        return True
    if anchor["event_type"] not in preset["event_types"] or preset["renderer"] not in _RENDERERS:
        return False
    if observation["visual_relation"]["baked_transition"] or observation["safety"]["critical_event"]:
        return False
    direction = observation["visual_relation"]["motion_direction"]
    if "motion_direction" in preset["requires"] and direction not in preset["motion_directions"]:
        return False
    preferred = preset["duration_us"]["preferred"]
    handles = observation["handles"]
    if "outgoing_tail_handle" in preset["requires"] and handles["outgoing_tail_us"] < preferred:
        return False
    if "incoming_head_handle" in preset["requires"] and handles["incoming_head_us"] < preferred:
        return False
    start, end = _times(anchor, preset)
    return 0 <= start <= end <= duration_us and end <= anchor["first_end_us"]


def _score(observation: dict, preset: dict, repeated: bool) -> dict:
    visual = observation["visual_relation"]
    timing = observation["timing_relation"]
    semantic = 35 if observation["semantic_relation"] in preset["semantic_relations"] else 0
    motion = 25 if visual["motion_direction"] in preset["motion_directions"] else 10
    continuity = (15 if visual["subject_relation"] in {"same_product", "same_subject"} else 0) + (10 if visual["brightness_change"] in {"none", "small"} else 0)
    rhythm = 10 if timing["speech_boundary"] or timing["beat_strength"] in {"medium", "strong"} else 0
    safety = 10 if not observation["safety"]["critical_event"] and not observation["safety"]["occupied_regions"] else 0
    penalty = 5 if repeated else 0
    total = semantic + motion + continuity + rhythm + safety - penalty
    return {
        "semantic": semantic, "motion": motion, "continuity": continuity,
        "rhythm": rhythm, "safety": safety, "repetition_penalty": penalty,
        "total": total,
    }


def _hard_decision(variant_id: str, anchor: dict, observation: dict, seed: int, *, state: str, reason: str, fallback_chain: list[str] | None = None) -> dict:
    safety_score = 10 if not observation["safety"]["critical_event"] and not observation["safety"]["occupied_regions"] else 0
    return {
        "transition_id": f"{variant_id}:{anchor['anchor_id']}", "variant_id": variant_id,
        "event_type": anchor["event_type"], "anchor_id": anchor["anchor_id"],
        "source_segment_ids": anchor["source_segment_ids"], "anchor_us": anchor["anchor_us"],
        "start_us": anchor["anchor_us"], "end_us": anchor["anchor_us"],
        "preset_id": "cut.hard", "render_mode": "hard_cut", "direction": "none",
        "intensity": "none", "score": {"total": 0, "best": 0, "safety": safety_score}, "seed": seed,
        "state": state, "reason": reason, "fallback_chain": fallback_chain or [], "sfx_cue": "none",
        "safety": copy.deepcopy(observation["safety"]),
    }


def plan_transition_motion(variant_id: str, timeline: dict, observations: dict, catalog: dict, seed: int) -> list[dict]:
    if not isinstance(timeline, dict) or timeline.get("video_id") != variant_id:
        raise ValueError("transition variant does not match timeline")
    catalog = load_transition_catalog(catalog)
    anchors, bound = _bound_observations(variant_id, timeline, observations)
    used_families: set[str] = set()
    previous_preset = previous_family = None
    presets = {preset["preset_id"]: preset for preset in catalog["presets"]}
    decisions = []
    interval_end = 0
    for anchor, observation in zip(anchors, bound):
        event_seed = _event_seed(seed, variant_id, anchor["anchor_id"])
        safety = observation["safety"]
        if safety["critical_event"] or safety["occupied_regions"]:
            reason = "critical_event" if safety["critical_event"] else "occupied_region_conflict"
            decisions.append(_hard_decision(variant_id, anchor, observation, event_seed, state="cancelled", reason=reason))
            previous_preset = previous_family = None
            continue
        outcomes = {}
        for target in catalog["presets"]:
            if anchor["event_type"] not in target["event_types"]:
                continue
            target_repeated = target["preset_id"] == previous_preset or target["family"] == previous_family
            target_total = _score(observation, target, target_repeated)["total"]
            chain = [target["preset_id"], *target["fallback_ids"]]
            reason = "eligible"
            for index, preset_id in enumerate(chain):
                candidate = presets[preset_id]
                start, end = _times(anchor, candidate)
                overlap = start < end and start < interval_end
                allowed_event = anchor["event_type"] in candidate["event_types"] or (index > 0 and preset_id == "cut.hard")
                allowed_family = preset_id == "cut.hard" or candidate["family"] in used_families or len(used_families) < 3
                if (allowed_event and allowed_family
                        and _eligible(anchor, observation, candidate, timeline["duration_us"])
                        and not overlap):
                    repeated = preset_id == previous_preset or candidate["family"] == previous_family
                    resolved = (
                        target_total, _score(observation, candidate, repeated), candidate,
                        index, start, end, chain,
                        reason if reason != "eligible" or index == 0 else "fallback",
                    )
                    current = outcomes.get(preset_id)
                    if current is None or target_total > current[0]:
                        outcomes[preset_id] = resolved
                    break
                if index == 0 and overlap:
                    reason = "interval_overlap"
        if not outcomes:
            decisions.append(_hard_decision(
                variant_id, anchor, observation, event_seed, state="hard_cut",
                reason="no_eligible_preset",
            ))
            previous_preset = previous_family = None
            continue
        resolved = sorted(outcomes.values(), key=lambda item: (-item[1]["total"], item[2]["preset_id"]))
        best = resolved[0][1]["total"]
        _, outcome_score, preset, fallback_index, start, end, chain, reason = random.Random(event_seed).choice([
            item for item in resolved if item[1]["total"] >= best - 5
        ])
        score = dict(outcome_score, best=best)
        fallback_chain = chain[:fallback_index + 1] if fallback_index else []
        direction = observation["visual_relation"]["motion_direction"] if "motion_direction" in preset["requires"] else preset["directions"][0]
        if preset["preset_id"] == "cut.hard":
            previous_preset = previous_family = None
        else:
            used_families.add(preset["family"])
            previous_preset, previous_family = preset["preset_id"], preset["family"]
            interval_end = end
        decisions.append({
            "transition_id": f"{variant_id}:{anchor['anchor_id']}", "variant_id": variant_id,
            "event_type": anchor["event_type"], "anchor_id": anchor["anchor_id"],
            "source_segment_ids": anchor["source_segment_ids"], "anchor_us": anchor["anchor_us"],
            "start_us": start, "end_us": end, "preset_id": preset["preset_id"],
            "render_mode": preset["render_mode"], "direction": direction,
            "intensity": "medium" if "medium" in preset["intensities"] else preset["intensities"][0],
            "score": score, "seed": event_seed,
            "state": "hard_cut" if preset["preset_id"] == "cut.hard" else ("downgraded" if fallback_index else "selected"),
            "reason": reason,
            "fallback_chain": fallback_chain, "sfx_cue": preset["sfx_cue"],
            "safety": copy.deepcopy(observation["safety"]),
        })
    return decisions


def _formal_edit_seed(job_dir: Path, batch: dict) -> int:
    try:
        reference = batch["edit_decisions"]
        if not isinstance(reference, dict) or reference.get("path") != "artifacts/06_edit/edit_decisions.json":
            raise ValueError
        path = regular_file(job_file(job_dir, reference["path"]), "edit decisions")
        if sha256_path(path) != reference["sha256"]:
            raise ValueError
        payload = json.loads(path.read_text(encoding="utf-8"))
        seed = payload["seed"]
        if not isinstance(seed, int) or isinstance(seed, bool) or seed < 0:
            raise ValueError
        return seed
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        raise ValueError("invalid transition edit seed") from None


def build_structured_transition_motion(job_dir: Path, job: dict, batch: dict) -> dict:
    if not isinstance(job, dict) or not isinstance(batch, dict):
        raise ValueError("invalid transition batch")
    seed = _formal_edit_seed(job_dir, batch)
    catalog = load_transition_catalog()
    observations = load_transition_observations(job_dir)
    try:
        references = batch["decisions"]
        if not isinstance(references, list) or not references:
            raise ValueError
        variants = [reference["variant_id"] for reference in references]
        if len(variants) != len(set(variants)):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError("invalid transition batch") from None
    if {item["variant_id"] for item in observations["observations"]} != set(variants):
        raise ValueError("foreign transition observation")
    decisions = []
    for reference in references:
        try:
            path = regular_file(job_file(job_dir, reference["timeline_path"]), "transition timeline")
            if sha256_path(path) != reference["timeline_sha256"]:
                raise ValueError("transition timeline hash mismatch")
            timeline = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(timeline, dict):
                raise ValueError
        except ValueError:
            raise
        except (OSError, json.JSONDecodeError, KeyError, TypeError):
            raise ValueError("invalid transition timeline") from None
        variant_observations = {
            "version": observations["version"],
            "observations": [
                item for item in observations["observations"]
                if item["variant_id"] == reference["variant_id"]
            ],
        }
        decisions.extend(plan_transition_motion(
            reference["variant_id"], timeline, variant_observations, catalog, seed,
        ))
    return {
        "mode": "structured_v1", "track_id": "transition_motion",
        "catalog_id": "tiktok_transition_motion_v1", "catalog_sha256": sha256_path(TRANSITION_CATALOG_PATH),
        "observations_path": TRANSITION_OBSERVATIONS_RELATIVE,
        "observations_sha256": sha256_path(job_file(job_dir, TRANSITION_OBSERVATIONS_RELATIVE)),
        "seed": seed, "state": "pending_verification", "decisions": decisions,
    }
