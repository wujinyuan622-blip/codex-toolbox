import hashlib
import json
import math
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path


V2_DIRECTORIES = ("inputs", "artifacts", "assets", "reviews", "state", "templates", "renders")
V2_SUBDIRECTORIES = (
    "artifacts/01_research", "artifacts/02_proposal", "artifacts/03_script",
    "artifacts/04_scene_plan", "artifacts/05_assets", "artifacts/06_edit",
    "artifacts/07_compose", "artifacts/08_capcut", "assets/materials",
    "assets/voice", "assets/music", "assets/sfx", "assets/captions",
    "assets/graphics", "reviews/gate_01", "reviews/gate_02", "reviews/gate_03",
    "reviews/gate_04", "reviews/gate_05", "reviews/gate_06", "state/checkpoints",
    "state/approvals", "state/errors", "state/history", "renders/previews",
    "renders/variants", "renders/final",
)
LEGACY_DIRECTORIES = ("materials", "scripts", "audio", "templates", "render")
JOB_FILES = ("job.json", "product.md")
LEGACY_EVIDENCE = (
    "materials/materials.json",
    "scripts/script.json",
    "audio/timings.json",
    "render/timeline.roughcut.json",
    "render/timeline.packaged.json",
)
SKILL1_HANDOFF_ARTIFACTS = {
    "product_facts_ref": "artifacts/01_research/product_facts_ref.json",
    "source_manifest": "artifacts/01_research/source_manifest.json",
    "asset_classification": "artifacts/01_research/asset_classification.json",
    "shot_manifest": "artifacts/01_research/shot_manifest.json",
    "selection": "artifacts/01_research/selection.json",
    "materials": "artifacts/01_research/materials.json",
    "purpose_match_index": "artifacts/01_research/purpose_match_index.json",
    "replacement_pools": "artifacts/01_research/replacement_pools.json",
    "material_coverage": "artifacts/01_research/material_coverage.json",
    "material_gap_report": "artifacts/01_research/material_gap_report.json",
    "source_integrity": "artifacts/01_research/evidence/source_integrity.json",
}


def sha256_path(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def job_file(job_dir: Path, value: object) -> Path:
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise ValueError("invalid job-local path")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("invalid job-local path")
    job_path = Path(job_dir)
    if job_path.is_symlink():
        raise ValueError("job directory must not be a symlink")
    root = job_path.resolve()
    path = root.joinpath(*parts)
    current = root
    for part in parts:
        current /= part
        if current.is_symlink():
            raise ValueError("path escapes job directory")
    path = path.resolve()
    if os.path.commonpath((str(root), str(path))) != str(root):
        raise ValueError("path escapes job directory")
    return path


def regular_file(path: Path, label: str) -> Path:
    if path.is_symlink() or not path.exists() or not stat.S_ISREG(os.lstat(path).st_mode):
        raise ValueError(f"{label} must be a regular file")
    return path


def legacy_word_timings_allowed(job_dir: Path) -> bool:
    """Legacy top-level word timings belong only to Audio Plan 1.0."""
    path = regular_file(
        job_file(job_dir, "artifacts/05_assets_audio/audio_plan.json"),
        "audio plan",
    )
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError("invalid audio plan") from error
    if not isinstance(plan, dict) or plan.get("version") not in {"1.0", "1.1"}:
        raise ValueError("invalid audio plan")
    return plan["version"] == "1.0"


def safe_relative_path(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise ValueError(f"invalid {label}")
    if any(part in {"", ".", ".."} for part in value.split("/")):
        raise ValueError(f"invalid {label}")
    return value


def verified_manifest_file(item: dict, label: str) -> Path:
    value = item.get("original_path")
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError(f"invalid {label} path")
    path = regular_file(Path(value), label).resolve()
    if path.stat().st_size != item.get("size_bytes"):
        raise ValueError(f"{label} size mismatch")
    if sha256_path(path) != item.get("sha256"):
        raise ValueError(f"{label} hash mismatch")
    return path


def schema_matches(value, schema, root=None):
    # ponytail: narrow local-schema subset; add keywords only when project schemas need them.
    if not isinstance(schema, dict):
        return False
    root = schema if root is None else root
    if "$ref" in schema:
        target = schema["$ref"]
        if not isinstance(target, str) or not target.startswith("#/"):
            return False
        resolved = root
        for part in target[2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            if not isinstance(resolved, dict) or part not in resolved:
                return False
            resolved = resolved[part]
        return schema_matches(value, resolved, root)
    if "allOf" in schema and not all(schema_matches(value, item, root) for item in schema["allOf"]):
        return False
    if "anyOf" in schema and not any(schema_matches(value, item, root) for item in schema["anyOf"]):
        return False
    if "not" in schema and schema_matches(value, schema["not"], root):
        return False
    if "if" in schema:
        condition = schema_matches(value, schema["if"], root)
        branch = schema.get("then" if condition else "else", {})
        if not schema_matches(value, branch, root):
            return False
    known = {"$schema","title","description","type","required","properties","additionalProperties","items","prefixItems","enum","const","$ref","$defs","allOf","anyOf","not","if","then","else","pattern","minLength","minItems","maxItems","uniqueItems","minimum","maximum","exclusiveMinimum","format"}
    if any(key not in known for key in schema):
        return False
    types = schema.get("type")
    if types:
        types = types if isinstance(types, list) else [types]
        checks = {"object": lambda: isinstance(value, dict), "array": lambda: isinstance(value, list), "string": lambda: isinstance(value, str), "integer": lambda: isinstance(value, int) and not isinstance(value, bool), "number": lambda: isinstance(value, (int,float)) and not isinstance(value,bool), "null": lambda: value is None, "boolean": lambda: isinstance(value,bool)}
        if not any(name in checks and checks[name]() for name in types):
            return False
    if "const" in schema and value != schema["const"]:
        return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    if isinstance(value, dict):
        if any(key not in value for key in schema.get("required", [])):
            return False
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False and any(key not in props for key in value):
            return False
        if any(key in props and not schema_matches(item, props[key], root) for key, item in value.items()):
            return False
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", len(value)):
            return False
        if schema.get("uniqueItems") and any(
            item in value[:index] for index, item in enumerate(value)
        ):
            return False
        if "prefixItems" in schema and any(
            not schema_matches(item, schema["prefixItems"][index], root)
            for index, item in enumerate(value[:len(schema["prefixItems"])])
        ):
            return False
        if "items" in schema and any(not schema_matches(item, schema["items"], root) for item in value):
            return False
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            return False
        if "pattern" in schema:
            try:
                if re.search(schema["pattern"], value) is None:
                    return False
            except (re.error, TypeError):
                return False
        if schema.get("format") == "date-time":
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return False
            if parsed.tzinfo is None:
                return False
    if isinstance(value, (int,float)) and not isinstance(value,bool):
        if isinstance(value, float) and not math.isfinite(value):
            return False
        if value < schema.get("minimum", value) or value > schema.get("maximum", value) or value <= schema.get("exclusiveMinimum", value - 1):
            return False
    return True


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def init_job(root: Path, job_id: str) -> Path:
    job_dir = root / job_id
    job_dir.mkdir(parents=True, exist_ok=False)
    for name in V2_DIRECTORIES + V2_SUBDIRECTORIES:
        (job_dir / name).mkdir()
    (job_dir / "product.md").write_text(f"# {job_id}\n", encoding="utf-8")
    (job_dir / "job.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0.0",
                "job_id": job_id,
                "workflow_version": "2.0.0",
                "test_mode": False,
                "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "product_ref": {"product_id": job_id},
                "platform": "tiktok",
                "language": "und",
                "canvas": {"width": 1080, "height": 1920},
                "fps": 30,
                "target_duration_us": None,
                "variant_count": 1,
                "runtimes": {"ffmpeg": None, "hyperframes": None, "capcut": None},
                "templates": {"audio": None, "packaging": None, "capcut": None},
                "extensions": {},
            },
            indent=2,
        ) + "\n",
        encoding="utf-8",
    )
    return job_dir


def job_format(job_dir: Path) -> str:
    try:
        job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        job = None
    if isinstance(job, dict) and job.get("schema_version") == "1.0.0":
        return "v2"
    if all((job_dir / name).exists() for name in LEGACY_DIRECTORIES):
        return "legacy"
    return "invalid"


def job_layout(job_dir: Path) -> dict[str, Path]:
    return {
        "inputs": job_dir / "inputs",
        "artifacts": job_dir / "artifacts",
        "assets": job_dir / "assets",
        "reviews": job_dir / "reviews",
        "state": job_dir / "state",
        "renders": job_dir / "renders",
    }


def material_layout(job_dir: Path) -> dict[str, Path]:
    format_name = job_format(job_dir)
    if format_name == "legacy":
        root = job_dir / "materials"
        return {
            "inventory": root / "materials.json",
            "clips": root / "clips",
            "analysis": root / "analysis",
        }
    if format_name == "v2":
        return {
            "inventory": job_dir / "artifacts" / "01_research" / "materials.json",
            "clips": job_dir / "assets" / "materials",
            "analysis": job_dir / "reviews" / "gate_01" / "materials",
        }
    raise ValueError("invalid job format")


def validate_job(job_dir: Path) -> list[str]:
    format_name = job_format(job_dir)
    if format_name == "invalid":
        return ["invalid job format"]
    directories = LEGACY_DIRECTORIES if format_name == "legacy" else V2_DIRECTORIES + V2_SUBDIRECTORIES
    errors = [
        f"missing directory: {name}"
        for name in directories
        if not (job_dir / name).is_dir()
    ]
    errors.extend(
        f"missing file: {name}"
        for name in JOB_FILES
        if not (job_dir / name).is_file()
    )
    return errors


def inspect_job(job_dir: Path) -> dict:
    """Return a read-only compatibility view for a legacy Job."""
    job_dir = Path(job_dir)
    if job_format(job_dir) != "legacy":
        raise ValueError("inspect_job supports legacy jobs only")
    try:
        payload = json.loads(regular_file(job_file(job_dir, "job.json"), "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        payload = {}
    job_id = payload.get("job_id") if isinstance(payload, dict) and isinstance(payload.get("job_id"), str) else "unavailable"
    evidence = [
        relative for relative in LEGACY_EVIDENCE
        if job_file(job_dir, relative).is_file()
    ]
    return {
        "format": "legacy",
        "job_id": job_id,
        "status": "needs_migration",
        "current_stage": "unavailable",
        "checkpoint": "unavailable",
        "approval": "unavailable",
        "blocker": "legacy_job_requires_migration",
        "evidence_paths": evidence,
        "next_command": "workflow inspect",
    }


def load_job(job_dir: Path) -> dict:
    job_dir = Path(job_dir)
    if job_format(job_dir) != "v2":
        raise ValueError("workflow requires a V2 job")
    errors = validate_job(job_dir)
    if errors:
        raise ValueError("; ".join(errors))
    payload = json.loads(
        regular_file(job_file(job_dir, "job.json"), "job.json").read_text(
            encoding="utf-8"
        )
    )
    if not isinstance(payload, dict):
        raise ValueError("invalid job.json")
    return payload


def _schema(name: str) -> dict:
    try:
        payload = json.loads((Path(__file__).parents[1] / "schemas" / name).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid schema: {name}") from error
    if not isinstance(payload, dict):
        raise ValueError(f"invalid schema: {name}")
    return payload


def _json_object(path: Path, label: str) -> dict:
    try:
        payload = json.loads(regular_file(path, label).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid {label}") from error
    if not isinstance(payload, dict):
        raise ValueError(f"invalid {label}")
    return payload


def _bound_json(job_dir: Path, reference: object, label: str, schema_name=None) -> dict:
    if not isinstance(reference, dict):
        raise ValueError(f"invalid {label} reference")
    path = regular_file(job_file(job_dir, reference.get("path")), label)
    if sha256_path(path) != reference.get("sha256"):
        raise ValueError(f"{label} hash mismatch")
    schema_path = regular_file(job_file(job_dir, reference.get("schema_path")), f"{label} schema")
    if sha256_path(schema_path) != reference.get("schema_sha256"):
        raise ValueError(f"{label} schema hash mismatch")
    if schema_name is not None:
        canonical = regular_file(Path(__file__).parents[1] / "schemas" / schema_name, f"{label} canonical schema")
        if reference.get("schema_path") != f"schemas/{schema_name}" or sha256_path(schema_path) != sha256_path(canonical):
            raise ValueError(f"{label} schema snapshot mismatch")
    payload = _json_object(path, label)
    schema = _json_object(schema_path, f"{label} schema")
    if not schema_matches(payload, schema):
        raise ValueError(f"{label} schema validation failed")
    if payload.get("revision") != reference.get("revision"):
        raise ValueError(f"{label} revision mismatch")
    return payload


def load_skill1_inputs(job_dir: Path, job: dict) -> dict:
    """Load the opt-in Skill 1 v3 contract and verify every bound byte."""
    job_dir = Path(job_dir)
    contract = _json_object(job_file(job_dir, "inputs/skill1-input.json"), "Skill 1 input")
    if not schema_matches(contract, _schema("skill1-input.schema.json")):
        raise ValueError("Skill 1 input schema validation failed")
    if contract.get("job_id") != job.get("job_id"):
        raise ValueError("Skill 1 input job_id mismatch")
    fixed_paths = {
        "product_intake": "inputs/product_intake.json",
        "production_manifest": "inputs/manifest.json",
        "reference_manifest": "inputs/references.json",
    }
    for key, expected in fixed_paths.items():
        if contract[key]["path"] != expected:
            raise ValueError(f"invalid {key} path")

    intake = _bound_json(job_dir, contract["product_intake"], "product intake", "product-intake.schema.json")
    manifest = _bound_json(job_dir, contract["production_manifest"], "production manifest", "input-manifest.schema.json")
    references = _bound_json(job_dir, contract["reference_manifest"], "reference manifest", "reference-manifest.schema.json")
    if any(payload.get("job_id") != job["job_id"] for payload in (intake, manifest, references)):
        raise ValueError("Skill 1 input job_id mismatch")
    if intake["product"]["product_id"] != job.get("product_ref", {}).get("product_id"):
        raise ValueError("product intake product_id mismatch")
    if intake["product"]["platform"] != job.get("platform"):
        raise ValueError("product intake platform mismatch")

    image_ids = []
    for image in intake["product_images"]:
        image_ids.append(image["image_id"])
        safe_relative_path(image["source_relative_path"], "product image relative path")
        verified_manifest_file(image, "product image")
    if len(image_ids) != len(set(image_ids)):
        raise ValueError("duplicate product image id")

    if intake["product_facts_ref"]["path"] != "inputs/product_facts.json":
        raise ValueError("invalid product facts path")
    if intake["claim_policy_ref"]["path"] != "inputs/claim_policy.json":
        raise ValueError("invalid claim policy path")
    facts = _bound_json(job_dir, intake["product_facts_ref"], "product facts", "product-facts-intake.schema.json")
    policy = _bound_json(job_dir, intake["claim_policy_ref"], "claim policy", "claim-policy.schema.json")
    if any(payload.get("job_id") != job["job_id"] for payload in (facts, policy)):
        raise ValueError("Product Intake job_id mismatch")

    fact_ids = [item["fact_id"] for item in facts["facts"]]
    if len(fact_ids) != len(set(fact_ids)):
        raise ValueError("duplicate fact id")
    known_images = set(image_ids)
    if any(set(item["evidence_image_ids"]) - known_images for item in facts["facts"]):
        raise ValueError("unknown product image evidence")
    claim_ids = [item["claim_id"] for item in policy["claims"]]
    if len(claim_ids) != len(set(claim_ids)):
        raise ValueError("duplicate claim id")
    known_facts = set(fact_ids)
    if any(set(item["source_fact_ids"]) - known_facts for item in policy["claims"]):
        raise ValueError("unknown claim fact reference")

    approval = intake["approval"]
    from .state import require_approval_actor
    require_approval_actor(
        job_dir, approval["decided_by"], approval.get("comment", "")
    )
    review = regular_file(job_file(job_dir, approval["review_path"]), "Product Intake review")
    if sha256_path(review) != approval["review_sha256"]:
        raise ValueError("Product Intake review hash mismatch")
    return {
        "skill1_input": contract,
        "product_intake": intake,
        "product_facts": facts,
        "claim_policy": policy,
        "manifest": manifest,
        "references": references,
    }


def validate_skill1_handoff(job_dir: Path, job: dict) -> dict:
    """Validate the formal Skill 1 package without changing its contents."""
    current = load_skill1_inputs(job_dir, job)
    handoff = _json_object(job_file(job_dir, "artifacts/01_research/skill1_handoff.json"), "Skill 1 handoff")
    if not schema_matches(handoff, _schema("skill1-handoff.schema.json")):
        raise ValueError("Skill 1 handoff schema validation failed")
    if handoff.get("job_id") != job.get("job_id"):
        raise ValueError("Skill 1 handoff job_id mismatch")
    if handoff["product_intake_ref"] != current["skill1_input"]["product_intake"]:
        raise ValueError("Skill 1 handoff Product Intake is stale")

    rows = handoff["artifacts"]
    artifact_ids = [item["artifact_id"] for item in rows]
    if len(artifact_ids) != len(set(artifact_ids)):
        raise ValueError("duplicate Skill 1 handoff artifact")
    missing = sorted(set(SKILL1_HANDOFF_ARTIFACTS) - set(artifact_ids))
    if missing:
        raise ValueError("missing Skill 1 handoff artifacts: " + ", ".join(missing))
    extra = sorted(set(artifact_ids) - set(SKILL1_HANDOFF_ARTIFACTS))
    if extra:
        raise ValueError("unknown Skill 1 handoff artifacts: " + ", ".join(extra))
    for row in rows:
        artifact_id = row["artifact_id"]
        if row["path"] != SKILL1_HANDOFF_ARTIFACTS[artifact_id]:
            raise ValueError(f"invalid Skill 1 handoff path: {artifact_id}")
        payload = _bound_json(job_dir, row, artifact_id.replace("_", " "))
        if payload.get("artifact_id") != artifact_id or payload.get("job_id") != job["job_id"]:
            raise ValueError(f"invalid Skill 1 handoff artifact: {artifact_id}")
    return handoff


def load_skill2_inputs(job_dir: Path, job: dict) -> dict:
    """Load only the current, hash-bound Skill 1 handoff for Skill 2."""
    job_dir = Path(job_dir)
    current = load_skill1_inputs(job_dir, job)
    handoff = validate_skill1_handoff(job_dir, job)
    rows = {row["artifact_id"]: row for row in handoff["artifacts"]}
    artifacts = {
        artifact_id: _bound_json(job_dir, row, artifact_id.replace("_", " "))
        for artifact_id, row in rows.items()
    }
    facts_ref = artifacts["product_facts_ref"]
    expected = {
        "product_intake_ref": current["skill1_input"]["product_intake"],
        "product_facts_ref": current["product_intake"]["product_facts_ref"],
        "claim_policy_ref": current["product_intake"]["claim_policy_ref"],
    }
    if any(facts_ref.get(name) != reference for name, reference in expected.items()):
        raise ValueError("Skill 1 handoff Product Intake facts are stale")
    return {
        "handoff": handoff,
        "artifacts": artifacts,
        "product_intake": current["product_intake"],
        "product_facts": current["product_facts"],
        "claim_policy": current["claim_policy"],
    }


def load_research_inputs(job_dir: Path, job: dict) -> dict:
    inputs = {}
    for name in ("manifest.json", "references.json", "brief.json"):
        path = job_file(job_dir, f"inputs/{name}")
        if not path.exists():
            raise ValueError(f"missing input: inputs/{name}")
        try:
            inputs[name] = json.loads(
                regular_file(path, f"inputs/{name}").read_text(encoding="utf-8")
            )
            if not isinstance(inputs[name], dict):
                raise ValueError(f"invalid input: inputs/{name}")
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(f"invalid input: inputs/{name}") from error
    manifest, references, brief = (
        inputs[name] for name in ("manifest.json", "references.json", "brief.json")
    )
    root = Path(__file__).parents[1] / "schemas"
    for payload, name in (
        (job, "job.schema.json"),
        (manifest, "input-manifest.schema.json"),
        (references, "reference-manifest.schema.json"),
    ):
        try:
            schema = json.loads((root / name).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(f"invalid schema: {name}") from error
        if not schema_matches(payload, schema):
            raise ValueError(f"schema validation failed: {name}")
    if any(payload.get("job_id") != job["job_id"] for payload in (manifest, references, brief)):
        raise ValueError("input job_id mismatch")
    allowed_brief_fields = {
        "job_id", "language", "target_duration_us", "cta", "facts",
        "claim_authorizations", "language_status", "target_duration_status",
        "test_scope",
    }
    if (
        not isinstance(brief.get("job_id"), str)
        or not brief["job_id"]
        or set(brief) - allowed_brief_fields
        or any(
            key in brief and (not isinstance(brief[key], str) or not brief[key].strip())
            for key in ("language_status", "target_duration_status", "test_scope")
        )
    ):
        raise ValueError("invalid brief")
    sources = manifest.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("invalid production input manifest")
    source_ids = [item.get("source_id") for item in sources]
    if (
        any(not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_-]+", value) is None for value in source_ids)
        or len(set(source_ids)) != len(source_ids)
    ):
        raise ValueError("invalid production source id")
    for item in sources:
        safe_relative_path(item.get("source_relative_path"), "source relative path")
        verified_manifest_file(item, "source")
    reference_items = references.get("references")
    if not isinstance(reference_items, list):
        raise ValueError("invalid references manifest")
    reference_ids = [item.get("reference_id") for item in reference_items]
    if (
        any(not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_-]+", value) is None for value in reference_ids)
        or len(set(reference_ids)) != len(reference_ids)
    ):
        raise ValueError("invalid reference id")
    for item in reference_items:
        if item.get("production_eligible") is not False:
            raise ValueError("invalid references manifest")
        safe_relative_path(item.get("source_relative_path"), "reference relative path")
        verified_manifest_file(item, "reference")
    if job_file(job_dir, "inputs/skill1-input.json").is_file():
        if any(key in brief for key in ("facts", "claim_authorizations")):
            raise ValueError("brief must not contain product facts in Skill 1 contract mode")
        contract = load_skill1_inputs(job_dir, job)
        inputs.update({
            "skill1-input.json": contract["skill1_input"],
            "product_intake.json": contract["product_intake"],
            "product_facts.json": contract["product_facts"],
            "claim_policy.json": contract["claim_policy"],
        })
    return inputs
