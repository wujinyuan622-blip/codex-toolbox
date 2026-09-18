"""Static Kokoro voice identity catalog validation and local eligibility."""

import hashlib
import json
from pathlib import Path

from tiktok_remix.audio import sha256_file, validate_multi_voice_duration
from tiktok_remix.framework import job_file, regular_file, schema_matches


REPO_ROOT = Path(__file__).parents[3]
SCHEMA_ROOT = REPO_ROOT / "schemas"


def _schema(name: str = "voice-catalog") -> dict:
    return json.loads((SCHEMA_ROOT / f"{name}.schema.json").read_text(encoding="utf-8"))


def _validate_static(catalog: object) -> dict:
    if not isinstance(catalog, dict) or not schema_matches(catalog, _schema()):
        raise ValueError("invalid voice catalog")
    voice_ids = [voice["voice_id"] for voice in catalog["voices"]]
    if len(voice_ids) != len(set(voice_ids)):
        raise ValueError("duplicate voice_id")
    return catalog


def load_voice_catalog(path: Path) -> dict:
    """Load static identity records without treating absent local assets as disabled."""
    try:
        catalog = json.loads(Path(path).read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("invalid voice catalog") from error
    catalog = _validate_static(catalog)
    asset_root = Path(catalog["asset_root"])
    catalog["asset_root"] = str(
        asset_root if asset_root.is_absolute() else REPO_ROOT / asset_root
    )
    return catalog


def eligible_voices(catalog: dict, *, language: str, excluded: set[str]) -> list[dict]:
    """Return only enabled, requested-language identities with verified local assets."""
    catalog = _validate_static(catalog)
    asset_root = Path(catalog["asset_root"])
    selected = []
    for voice in catalog["voices"]:
        if (
            voice["voice_id"] in excluded
            or voice["language"] != language
            or voice["status"] != "enabled"
        ):
            continue
        asset = asset_root / voice["filename"]
        if not asset.is_file() or asset.stat().st_size != voice["size_bytes"]:
            continue
        if sha256_file(asset) != voice["asset_sha256"]:
            continue
        selected.append(dict(voice))
    return selected


def _plan_sha256(plan: dict) -> str:
    return hashlib.sha256(json.dumps(
        {key: value for key, value in plan.items() if key != "plan_sha256"},
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _validate_planned_plan(plan: dict, catalog: dict, catalog_path: Path) -> None:
    required = {"slots", "fallback_voice_ids", "voice_assets", "plan_sha256", "catalog_sha256"}
    if not required <= plan.keys() or plan["plan_sha256"] != _plan_sha256(plan):
        raise ValueError("invalid planned multi-voice output")
    if plan["catalog_sha256"] != sha256_file(catalog_path):
        raise ValueError("voice catalog hash mismatch")
    validate_multi_voice_duration(plan["target_duration_us"])
    slots = plan["slots"]
    if len(slots) != plan["target_count"]:
        raise ValueError("planned slot count does not match target count")
    if len(plan["slot_profiles"]) != plan["target_count"]:
        raise ValueError("slot profile count does not match target count")
    if [item["slot_id"] for item in slots] != [
        f"slot_{index:03d}" for index in range(1, plan["target_count"] + 1)
    ]:
        raise ValueError("planned slot ids are invalid")
    if [item["profile"] for item in slots] != plan["slot_profiles"]:
        raise ValueError("planned slot profiles do not match plan")
    slot_ids = [item["voice_id"] for item in slots]
    fallback_ids = plan["fallback_voice_ids"]
    if len(slot_ids + fallback_ids) != len(set(slot_ids + fallback_ids)):
        raise ValueError("planned voice ids overlap")
    expected_assets = {
        voice["voice_id"]: voice["asset_sha256"]
        for voice in catalog["voices"] if voice["voice_id"] in set(slot_ids + fallback_ids)
    }
    if plan["voice_assets"] != expected_assets:
        raise ValueError("planned voice asset facts do not match catalog")
    if any(item["asset_sha256"] != expected_assets.get(item["voice_id"]) for item in slots):
        raise ValueError("planned slot asset hash mismatch")


def validate_multi_voice_documents(
    catalog: dict,
    *,
    plan: dict,
    candidates: dict,
    batch_state: dict,
    technical_matrix: dict,
    decision: dict,
    decision_path: Path,
    technical_matrix_path: Path,
    handoff: dict,
    catalog_path: Path,
    batch_job_dir: Path,
) -> None:
    """Validate catalog membership, per-document identity, and ready handoff scope."""
    catalog = _validate_static(catalog)
    catalog_path = Path(catalog_path)
    if load_voice_catalog(catalog_path) != catalog:
        raise ValueError("catalog document mismatch")
    try:
        recorded_decision = json.loads(Path(decision_path).read_text(encoding="utf-8"))
        recorded_matrix = json.loads(Path(technical_matrix_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError("invalid multi-voice evidence document") from error
    if decision != recorded_decision or technical_matrix != recorded_matrix:
        raise ValueError("multi-voice evidence document mismatch")
    documents = {
        "multi-voice-plan": plan,
        "candidate-voices": candidates,
        "batch-state": batch_state,
        "technical-matrix": technical_matrix,
        "multi-voice-gate4-decision": decision,
        "audio-handoff": handoff,
    }
    for name, document in documents.items():
        if not schema_matches(document, _schema(name)):
            raise ValueError(f"invalid {name}")
    _validate_planned_plan(plan, catalog, catalog_path)
    if candidates["language"] != plan["language"]:
        raise ValueError("candidate language does not match plan")

    identity_groups = {
        "plan": [item["voice_id"] for item in plan.get("slots", [])],
        "candidates": [item["voice_id"] for item in candidates["candidates"]],
        "batch_state": [item["voice_id"] for item in batch_state["voices"]],
        "technical_matrix": [item["voice_id"] for item in technical_matrix["rows"]],
        "decision": [item["voice_id"] for item in decision["voices"]],
        "handoff": [item["voice_id"] for item in handoff["assets"]],
    }
    for name, voice_ids in identity_groups.items():
        if len(voice_ids) != len(set(voice_ids)):
            raise ValueError(f"duplicate voice_id in {name}")

    catalog_ids = {voice["voice_id"] for voice in catalog["voices"]}
    if any(not set(voice_ids) <= catalog_ids for voice_ids in identity_groups.values()):
        raise ValueError("voice_id is not in catalog")

    excluded = {
        item["voice_id"] for item in candidates["candidates"]
        if item["status"] == "excluded"
    }
    declared_eligible = {
        item["voice_id"] for item in candidates["candidates"]
        if item["status"] == "eligible"
    }
    verified_eligible = {
        voice["voice_id"] for voice in eligible_voices(
            catalog, language=candidates["language"], excluded=excluded,
        )
    }
    if declared_eligible != verified_eligible:
        raise ValueError("candidate eligibility does not match verified assets")

    target = plan["target_count"]
    if (
        batch_state["status"] != "completed"
        or batch_state["batch_id"] != plan["plan_sha256"]
        or technical_matrix["plan_sha256"] != plan["plan_sha256"]
        or technical_matrix["target_count"] != target
        or decision["decision"] != "approved"
        or decision["plan_sha256"] != plan["plan_sha256"]
        or decision["target_count"] != target
        or decision["technical_matrix_sha256"] != sha256_file(technical_matrix_path)
        or handoff["target_count"] != target
        or handoff["plan_sha256"] != plan["plan_sha256"]
        or handoff["technical_matrix_sha256"] != sha256_file(technical_matrix_path)
        or handoff["gate4_decision_sha256"] != sha256_file(decision_path)
    ):
        raise ValueError("multi-voice evidence identity mismatch")

    completed = [item for item in batch_state["slots"] if item["status"] == "completed"]
    rows = technical_matrix["rows"]
    if len(completed) != target or len(rows) != target or len(handoff["assets"]) != target:
        raise ValueError("multi-voice target count mismatch")
    state_identity = [
        (item["slot_id"], item["voice_id"], item["child_job"])
        for item in completed
    ]
    row_identity = [
        (item["slot_id"], item["voice_id"], item["child_job"])
        for item in rows
    ]
    decision_identity = [
        (item["slot_id"], item["voice_id"], item["voice_sha256"])
        for item in decision["voices"]
    ]
    current_identity = [
        (item["slot_id"], item["voice_id"], item["formal_sha256"]["voice"])
        for item in rows
    ]
    if state_identity != row_identity or decision_identity != current_identity:
        raise ValueError("multi-voice slot or voice identity mismatch")
    planned_profiles = {item["slot_id"]: item["profile"] for item in plan["slots"]}
    if (
        [item["slot_id"] for item in completed] != list(planned_profiles)
        or any(row["profile"] != planned_profiles.get(row["slot_id"]) for row in rows)
    ):
        raise ValueError("multi-voice slot profile mismatch")
    if any(
        row["voice_asset_sha256"] != plan["voice_assets"].get(row["voice_id"])
        for row in rows
    ):
        raise ValueError("multi-voice row voice asset mismatch")
    if not set(identity_groups["handoff"]) <= verified_eligible:
        raise ValueError("handoff contains an ineligible voice")

    batch = Path(batch_job_dir)
    for state_slot, row, asset in zip(completed, rows, handoff["assets"]):
        base = state_slot["child_job"] + "/audio"
        expected = {
            "slot_id": state_slot["slot_id"], "voice_id": state_slot["voice_id"],
            "voice_path": f"{base}/voice.wav",
            "voice_sha256": row["formal_sha256"]["voice"],
            "timings_path": f"{base}/timings.json",
            "timings_sha256": row["formal_sha256"]["timings"],
            "word_timings_path": f"{base}/word_timings.json",
            "word_timings_sha256": row["formal_sha256"]["word_timings"],
        }
        if asset != expected:
            raise ValueError("handoff asset does not match current slot facts")
        for path_key, sha_key in (
            ("voice_path", "voice_sha256"),
            ("timings_path", "timings_sha256"),
            ("word_timings_path", "word_timings_sha256"),
        ):
            path = regular_file(job_file(batch, asset[path_key]), f"handoff {path_key}")
            if sha256_file(path) != asset[sha_key]:
                raise ValueError(f"handoff {path_key} hash mismatch")
