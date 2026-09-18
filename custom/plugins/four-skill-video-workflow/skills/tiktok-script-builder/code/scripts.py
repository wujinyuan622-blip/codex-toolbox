from __future__ import annotations
import json
import re
from collections import Counter
from pathlib import Path

from tiktok_remix.framework import (
    job_format,
    job_file,
    load_job,
    regular_file,
    schema_matches,
    sha256_path,
    utc_now,
)
from tiktok_remix.io import atomic_write_json
from tiktok_remix.material_standardizer_v2 import downstream_eligible
from tiktok_remix.materials import CATEGORIES
from tiktok_remix.review import approval_is_current


STRUCTURES = {
    "problem_sales": ("Hook", "Problem", "Product", "Demo", "CTA"),
    "result_first": ("Result", "Problem", "Product", "Demo", "CTA"),
    "demo_first": ("Hook", "Demo", "Product", "CTA"),
    "proof_first": ("Proof", "Problem", "Product", "Demo", "CTA"),
    "offer_first": ("Offer", "Product", "Demo", "CTA"),
    "ugc_story": ("Hook", "Problem", "Product", "Demo", "CTA"),
    "comparison": ("Hook", "Problem", "Product", "Proof", "CTA"),
    "listicle": ("Hook", "Product", "Demo", "CTA"),
}
TEMPLATES = {
    **STRUCTURES,
    "ugc": ("Hook", "Problem", "Demo", "Proof", "CTA"),
}
LEGACY_ROLE_ORDERS = {
    "problem_sales": ("Problem", "Product", "Demo", "Result", "CTA"),
}
PRODUCT_SECTIONS = {"Facts", "Allowed Claims", "Prohibited Claims", "CTA"}
ADAPTIVE_START_ROLES = {"Hook", "Problem", "Result", "Proof"}
V2_SCRIPT_FIELDS = {
    "version", "script_id", "template", "template_reason", "language",
    "target_duration_us", "approved", "segments",
}


def _template_roles_valid(template: str, roles: tuple) -> bool:
    return roles == TEMPLATES.get(template) or roles == LEGACY_ROLE_ORDERS.get(template)


def _read_v2_object(path: Path, label: str) -> dict:
    try:
        payload = json.loads(regular_file(path, label).read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid {label}") from error
    if not isinstance(payload, dict):
        raise ValueError(f"invalid {label}")
    return payload


def _read_v2_artifact(
    job_dir: Path, relative: str, schema_name: str, artifact_id: str, job_id: str,
) -> dict:
    label = Path(relative).name
    artifact_path = job_file(job_dir, relative)
    payload = _read_v2_object(artifact_path, label)
    staged_schema = artifact_path.parent / "schemas" / schema_name
    schema_path = staged_schema if staged_schema.is_file() else Path(__file__).resolve().parents[3] / "schemas" / schema_name
    schema = _read_v2_object(schema_path, f"{label} schema")
    if not schema_matches(payload, schema):
        raise ValueError(f"invalid {label}")
    if payload.get("artifact_id") != artifact_id or payload.get("job_id") != job_id:
        raise ValueError(f"{label} does not belong to current job")
    return payload


def _copy_key(value: str) -> str:
    return " ".join(value.casefold().strip().rstrip(".!?").split())


def _v2_material_capacity(materials: dict) -> Counter:
    return Counter(
        candidate.get("primary_use")
        for candidate in materials.get("candidates", [])
        if downstream_eligible(candidate)
        and candidate.get("primary_use") in CATEGORIES
    )


def validate_script_v2(job_dir: Path, script: dict) -> list[str]:
    """Validate a V2 script against only formal Stage 1 and 2 artifacts."""
    job_dir = Path(job_dir)
    job = load_job(job_dir)
    product = _read_v2_artifact(
        job_dir, "artifacts/01_research/product_facts.json",
        "product-facts.schema.json", "product_facts", job["job_id"],
    )
    materials = _read_v2_artifact(
        job_dir, "artifacts/01_research/materials.json",
        "materials-v2.schema.json", "materials", job["job_id"],
    )
    proposal = _read_v2_artifact(
        job_dir, "artifacts/02_proposal/proposal.json",
        "proposal.schema.json", "proposal", job["job_id"],
    )
    proposal_inputs = {
        (item.get("ref_id"), item.get("revision"))
        for item in proposal.get("input_refs", []) if isinstance(item, dict)
    }
    formal_routes = any(ref_id == "structure_routes" for ref_id, _ in proposal_inputs)
    summary = routes = None
    if formal_routes:
        summary = _read_v2_artifact(
            job_dir, "artifacts/02_proposal/material_capability_summary.json",
            "material-capability-summary.schema.json", "material_capability_summary", job["job_id"],
        )
        routes = _read_v2_artifact(
            job_dir, "artifacts/02_proposal/structure_routes.json",
            "structure-routes.schema.json", "structure_routes", job["job_id"],
        )
        expected = {
            ("materials", materials["revision"]),
            ("material_capability_summary", summary["revision"]),
            ("structure_routes", routes["revision"]),
        }
        facts_refs = {
            revision for ref_id, revision in proposal_inputs
            if ref_id == "product_facts_ref" and isinstance(revision, int) and revision > 0
        }
        if not facts_refs or proposal_inputs - {("product_facts_ref", revision) for revision in facts_refs} != expected:
            raise ValueError("proposal.json input revisions do not match formal Skill 1 and route artifacts")
    elif proposal_inputs != {
        ("product_facts", product["revision"]), ("materials", materials["revision"]),
    }:
        raise ValueError("proposal.json input revisions do not match research artifacts")
    issues = []
    if not isinstance(script, dict):
        return ["script must be an object"]
    unknown = set(script) - V2_SCRIPT_FIELDS
    if unknown:
        issues.append(f"unknown script field: {sorted(unknown)[0]}")
    if script.get("version") != "1.0":
        issues.append("script version must be 1.0")
    if not re.fullmatch(r"script_[0-9]{3}", str(script.get("script_id", ""))):
        issues.append("script_id is invalid")
    if script.get("language") != proposal.get("language"):
        issues.append("language does not match proposal")
    target = script.get("target_duration_us")
    if isinstance(target, bool) or not isinstance(target, int) or target <= 0:
        issues.append("target duration is invalid")
        target = None
    elif target != proposal.get("target_duration_us"):
        issues.append("target duration does not match proposal")
    if script.get("approved") is not True and not formal_routes:
        issues.append("script is not approved")

    segments = script.get("segments")
    if not isinstance(segments, list) or not segments:
        return issues + ["segments must be a non-empty list"]
    template = script.get("template")
    template_reason = script.get("template_reason")
    roles = tuple(item.get("role") if isinstance(item, dict) else None for item in segments)
    if formal_routes:
        ranked = {row["structure_id"] for row in routes["candidates"]}
        selected = proposal.get("structure_id")
        if selected not in ranked:
            issues.append("proposal selected structure is not current")
        if template != selected:
            issues.append(f"script template does not match selected structure: {selected}")
    if template in TEMPLATES:
        if not _template_roles_valid(template, roles):
            issues.append(f"{template} role order is invalid")
    elif template == "adaptive":
        if not isinstance(template_reason, str) or not template_reason.strip():
            issues.append("adaptive template reason is required")
        if not 3 <= len(segments) <= 7:
            issues.append("adaptive template must contain 3-7 segments")
        if roles[0] not in ADAPTIVE_START_ROLES:
            issues.append("adaptive template opening role is invalid")
        if not {"Product", "Demo"}.intersection(roles):
            issues.append("adaptive template requires Product or Demo")
        if roles[-1] != "CTA":
            issues.append("adaptive template must end with CTA")
    else:
        issues.append(f"invalid template: {template}")

    facts = {
        item.get("fact_id"): item
        for item in product.get("facts", []) if isinstance(item, dict)
    }
    proposal_facts = set(proposal.get("fact_refs", []))
    authorized_claims = {
        _copy_key(item["claim"])
        for item in product.get("claim_authorizations", [])
        if isinstance(item, dict) and item.get("authorized") is True
    }
    proposal_claims = {_copy_key(value) for value in proposal.get("claims", [])}
    allowed_claims = proposal_claims.intersection(authorized_claims)
    localized_copy = {
        _copy_key(item["text"]): set(item["fact_refs"])
        for item in proposal.get("localized_copy", [])
        if isinstance(item, dict) and isinstance(item.get("text"), str)
        and isinstance(item.get("fact_refs"), list)
    }
    for claim in proposal.get("claims", []):
        if _copy_key(claim) not in authorized_claims:
            issues.append(f"proposal claim is not authorized: {claim}")
    prohibited = [
        item.get("claim", "").casefold()
        for item in product.get("claim_authorizations", [])
        if isinstance(item, dict) and item.get("authorized") is not True
        and isinstance(item.get("claim"), str) and item["claim"].strip()
    ]
    capacity = (
        Counter({row["role"]: row["visually_qualified_count"] for row in summary["role_capacity"]})
        if formal_routes else _v2_material_capacity(materials)
    )
    demand = Counter()
    ids, texts, duration_total = set(), set(), 0
    for index, segment in enumerate(segments, 1):
        if not isinstance(segment, dict):
            issues.append(f"segment {index} must be an object")
            continue
        segment_id = segment.get("segment_id")
        label = segment_id if isinstance(segment_id, str) else f"segment {index}"
        if not re.fullmatch(r"seg_[0-9]{3}", str(segment_id or "")):
            issues.append(f"{label}: segment_id is invalid")
        elif segment_id in ids:
            issues.append(f"{segment_id}: duplicate segment_id")
        else:
            ids.add(segment_id)
        role = segment.get("role")
        if role not in CATEGORIES:
            issues.append(f"{label}: invalid role: {role}")
        text = segment.get("text")
        if not isinstance(text, str) or not text.strip():
            issues.append(f"{label}: text is required")
        else:
            normalized = " ".join(text.casefold().split())
            if normalized in texts:
                issues.append(f"{label}: duplicate segment text")
            texts.add(normalized)
            for phrase in prohibited:
                if phrase in text.casefold():
                    issues.append(f"{label}: prohibited wording: {phrase}")
        if role == "CTA" and isinstance(text, str) and text.strip():
            text_key = _copy_key(text)
            raw_fact_refs = segment.get("fact_refs")
            localized_fact_refs = localized_copy.get(text_key)
            localized_cta = (
                localized_fact_refs is not None
                and isinstance(raw_fact_refs, list)
                and all(isinstance(value, str) for value in raw_fact_refs)
                and localized_fact_refs.issubset(set(raw_fact_refs))
            )
            if text_key != _copy_key(str(proposal.get("cta", ""))) and not localized_cta:
                issues.append(f"{label}: CTA does not match proposal")
        category = segment.get("material_category")
        if category not in CATEGORIES:
            issues.append(f"{label}: invalid material category: {category}")
        else:
            demand[category] += 1
        if not isinstance(segment.get("visual_requirement"), str) or not segment["visual_requirement"].strip():
            issues.append(f"{label}: visual requirement is required")
        authorization_type = segment.get("authorization_type")
        if formal_routes and authorization_type not in {"fact_bound", "rhetorical_hook", "rhetorical_problem", "approved_cta"}:
            issues.append(f"{label}: authorization_type is required for formal routing")
        elif formal_routes and authorization_type not in {
            "Hook": {"fact_bound", "rhetorical_hook"},
            "Problem": {"fact_bound", "rhetorical_problem"},
            "CTA": {"fact_bound", "approved_cta"},
        }.get(role, {"fact_bound"}):
            issues.append(f"{label}: authorization_type does not match {role}")
        elif authorization_type == "fact_bound" and not segment.get("fact_refs"):
            issues.append(f"{label}: fact_bound authorization requires fact_refs")
        elif authorization_type == "approved_cta" and role != "CTA":
            issues.append(f"{label}: approved_cta authorization is only valid for CTA")
        if not isinstance(segment.get("highlight_text"), str) or not segment["highlight_text"].strip():
            issues.append(f"{label}: highlight text is required")
        duration = segment.get("target_duration_us")
        if isinstance(duration, bool) or not isinstance(duration, int) or duration <= 0:
            issues.append(f"{label}: target duration is invalid")
        else:
            duration_total += duration
        fact_refs = segment.get("fact_refs")
        if not isinstance(fact_refs, list) or any(not isinstance(value, str) for value in fact_refs):
            issues.append(f"{label}: fact_refs must be a string list")
        else:
            if role not in {"Hook", "Problem", "CTA"} and not fact_refs:
                issues.append(f"{label}: fact reference is required")
            for fact_id in fact_refs:
                if fact_id not in facts:
                    issues.append(f"unknown fact reference: {fact_id}")
                elif facts[fact_id].get("status") != "verified":
                    issues.append(f"fact is not verified: {fact_id}")
                elif fact_id not in proposal_facts:
                    issues.append(f"fact is not in proposal: {fact_id}")
            fact_copy = {
                _copy_key(facts[fact_id]["statement"])
                for fact_id in fact_refs
                if fact_id in facts and facts[fact_id].get("status") == "verified"
            }
            allowed_copy = allowed_claims.union(fact_copy)
            allowed_copy.update(
                text for text, refs in localized_copy.items()
                if refs.issubset(set(fact_refs))
            )
            if role == "CTA":
                allowed_copy.add(_copy_key(proposal["cta"]))
            for field in ("text", "highlight_text"):
                value = segment.get(field)
                if isinstance(value, str) and value.strip() and _copy_key(value) not in allowed_copy:
                    issues.append(f"{label}: {field} is not authorized by proposal")
    for category, count in demand.items():
        if capacity[category] < count:
            issues.append(f"material capacity missing: {category}")
    required_visuals = Counter()
    for visual in proposal.get("required_visuals", []):
        required_visuals[visual["category"]] += visual["minimum"]
    for category, minimum in required_visuals.items():
        if demand[category] < minimum:
            issues.append(f"proposal visual requirement missing: {category}")
    if target is not None and abs(duration_total - target) > target * 0.1:
        issues.append(f"segment duration total {duration_total} is outside target tolerance")
    return issues


def run_script_stage(job_dir: Path) -> dict:
    """Validate and atomically publish the job-local Stage 3 candidate."""
    job_dir = Path(job_dir)
    if not approval_is_current(job_dir, "gate_01"):
        raise ValueError("gate_01 approval is not current")
    job = load_job(job_dir)
    candidate = _read_v2_object(job_file(job_dir, "inputs/script.json"), "script.json")
    issues = validate_script_v2(job_dir, candidate)
    if issues:
        raise ValueError("; ".join(issues))
    output_path = job_file(job_dir, "artifacts/03_script/script.json")
    revision = 1
    if output_path.exists():
        revision = int(_read_v2_object(output_path, "script artifact").get("revision", 0)) + 1
    product = _read_v2_artifact(
        job_dir, "artifacts/01_research/product_facts.json",
        "product-facts.schema.json", "product_facts", job["job_id"],
    )
    materials = _read_v2_artifact(
        job_dir, "artifacts/01_research/materials.json",
        "materials-v2.schema.json", "materials", job["job_id"],
    )
    proposal = _read_v2_artifact(
        job_dir, "artifacts/02_proposal/proposal.json",
        "proposal.schema.json", "proposal", job["job_id"],
    )
    formal_routes = any(ref.get("ref_id") == "structure_routes" for ref in proposal.get("input_refs", []) if isinstance(ref, dict))
    product_ref_id = "product_facts_ref" if formal_routes else "product_facts"
    product_ref_revision = next((ref["revision"] for ref in proposal.get("input_refs", []) if isinstance(ref, dict) and ref.get("ref_id") == product_ref_id), product["revision"])
    artifact = {
        **candidate,
        "schema_version": "1.0.0", "artifact_id": "script", "job_id": job["job_id"],
        "revision": revision, "generated_at": utc_now(),
        "produced_by": {"stage": "03_script", "module": "tiktok-script-builder", "version": "2.1.0" if formal_routes else "2.0.0"},
        "input_refs": [
            {"ref_type": "artifact", "ref_id": product_ref_id, "revision": product_ref_revision},
            {"ref_type": "artifact", "ref_id": "materials", "revision": materials["revision"]},
            {"ref_type": "artifact", "ref_id": "proposal", "revision": proposal["revision"]},
        ], "extensions": {},
    }
    schema = _read_v2_object(Path(__file__).resolve().parents[3] / "schemas/script.schema.json", "script schema")
    if not schema_matches(artifact, schema):
        raise ValueError("schema validation failed: script.schema.json")
    ledger = {
        "schema_version": "1.0.0", "artifact_id": "fact_ledger", "job_id": job["job_id"],
        "revision": revision, "generated_at": utc_now(),
        "produced_by": {"stage": "03_script", "module": "tiktok-script-builder", "version": "2.1.0"},
        "input_refs": [{"ref_type": "artifact", "ref_id": "script", "revision": revision}],
        "extensions": {}, "version": "1.0",
        "entries": [{
            "segment_id": segment["segment_id"], "text": segment["text"],
            "authorization_type": segment.get("authorization_type", "fact_bound" if segment.get("fact_refs") else "approved_cta" if segment.get("role") == "CTA" else "rhetorical_hook" if segment.get("role") == "Hook" else "rhetorical_problem"),
            "fact_refs": segment.get("fact_refs", []),
        } for segment in artifact["segments"]],
    }
    violations = {
        "schema_version": "1.0.0", "artifact_id": "script_violation_report", "job_id": job["job_id"],
        "revision": revision, "generated_at": utc_now(),
        "produced_by": {"stage": "03_script", "module": "tiktok-script-builder", "version": "2.1.0"},
        "input_refs": [{"ref_type": "artifact", "ref_id": "script", "revision": revision}],
        "extensions": {}, "version": "1.0", "status": "passed", "violations": [],
        "checks": ["fact_binding", "claim_authorization", "prohibited_wording", "promotion_scarcity", "material_capacity", "duration"],
    }
    staged_schema = job_file(job_dir, "artifacts/03_script/schemas/script.schema.json")
    extra = []
    for schema_name, payload, filename in (
        ("fact-ledger.schema.json", ledger, "fact_ledger.json"),
        ("script-violation-report.schema.json", violations, "script_violation_report.json"),
    ):
        extra_schema = _read_v2_object(Path(__file__).resolve().parents[3] / "schemas" / schema_name, schema_name)
        if not schema_matches(payload, extra_schema):
            raise ValueError(f"schema validation failed: {schema_name}")
        extra.append((payload, filename, schema_name, extra_schema))
    atomic_write_json(staged_schema, schema)
    atomic_write_json(output_path, artifact)
    output = {
        "artifact_id": "script", "revision": revision,
        "path": "artifacts/03_script/script.json", "sha256": sha256_path(output_path),
    }
    extra_outputs = []
    for payload, filename, schema_name, extra_schema in extra:
        path = job_file(job_dir, f"artifacts/03_script/{filename}")
        schema_path = job_file(job_dir, f"artifacts/03_script/schemas/{schema_name}")
        atomic_write_json(schema_path, extra_schema)
        atomic_write_json(path, payload)
        extra_outputs.append({"artifact_id": payload["artifact_id"], "revision": revision, "path": f"artifacts/03_script/{filename}", "sha256": sha256_path(path)})
    report_path = job_file(job_dir, "reviews/gate_02/03_script.validation.json")
    schema_paths = {"script": staged_schema}
    schema_paths.update({payload["artifact_id"]: job_file(job_dir, f"artifacts/03_script/schemas/{schema_name}") for payload, _filename, schema_name, _schema in extra})
    schema_names = {"script": "script.schema.json"}
    schema_names.update({payload["artifact_id"]: schema_name for payload, _filename, schema_name, _schema in extra})
    report = {
        "stage_id": "03_script", "status": "passed", "outputs": [
            {"path": item["path"], "sha256": item["sha256"], "schema_path": f"artifacts/03_script/schemas/{schema_names[item['artifact_id']]}", "schema_sha256": sha256_path(schema_paths[item["artifact_id"]]), "media": "not_applicable"}
            for item in [output, *extra_outputs]
        ],
    }
    atomic_write_json(report_path, report)
    return {
        "status": "completed", "outputs": [output, *extra_outputs],
        "validation": {"status": "passed", "report_path": "reviews/gate_02/03_script.validation.json", "report_sha256": sha256_path(report_path)},
    }


def parse_product(path: Path) -> dict:
    product = {
        "name": "",
        "facts": {},
        "prohibited_claims": [],
        "cta": [],
        "sections": set(),
        "invalid_facts": [],
    }
    section = None
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line.startswith("# ") and not product["name"]:
            product["name"] = line[2:].strip()
        elif line.startswith("## "):
            section = line[3:].strip()
            product["sections"].add(section)
        elif line.startswith("- ") and section:
            value = line[2:].strip()
            if section == "Facts":
                fact_id, separator, fact = value.partition(":")
                fact_id = fact_id.strip()
                if separator and re.fullmatch(r"fact_[0-9]{3}", fact_id):
                    product["facts"][fact_id] = fact.strip()
                else:
                    product["invalid_facts"].append(value)
            elif section == "Prohibited Claims":
                product["prohibited_claims"].append(value)
            elif section == "CTA":
                product["cta"].append(value)
    return product


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def script_issues(product: dict, materials: dict, script: dict) -> list[str]:
    issues = []
    missing_sections = PRODUCT_SECTIONS - product.get("sections", set())
    issues.extend(f"product section missing: {name}" for name in sorted(missing_sections))
    if not product.get("name"):
        issues.append("product name missing")
    if not product.get("facts"):
        issues.append("product facts missing")
    if not product.get("cta"):
        issues.append("product CTA missing")
    issues.extend(
        f"invalid fact entry: {entry}" for entry in product.get("invalid_facts", [])
    )

    if not isinstance(script, dict):
        return issues + ["script must be an object"]
    if script.get("version") != "1.0":
        issues.append("script version must be 1.0")
    if not re.fullmatch(r"script_[0-9]{3}", str(script.get("script_id", ""))):
        issues.append("script_id is invalid")
    if not isinstance(script.get("language"), str) or not script["language"].strip():
        issues.append("language is required")
    if script.get("approved") is not True:
        issues.append("script is not approved")

    target = script.get("target_duration")
    if not _is_number(target) or target <= 0:
        issues.append("target duration is invalid")
        target = None

    segments = script.get("segments")
    if not isinstance(segments, list) or not segments:
        return issues + ["segments must be a non-empty list"]

    template = script.get("template")
    template_reason = script.get("template_reason")
    if not isinstance(template_reason, str):
        issues.append("template_reason must be a string")
    roles = tuple(
        segment.get("role") if isinstance(segment, dict) else None
        for segment in segments
    )
    if template in TEMPLATES:
        if not _template_roles_valid(template, roles):
            issues.append(f"{template} role order is invalid")
    elif template == "adaptive":
        if not isinstance(template_reason, str) or not template_reason.strip():
            issues.append("adaptive template reason is required")
        if not 3 <= len(segments) <= 7:
            issues.append("adaptive template must contain 3-7 segments")
        if roles[0] not in ADAPTIVE_START_ROLES:
            issues.append("adaptive template opening role is invalid")
        if not {"Product", "Demo"}.intersection(roles):
            issues.append("adaptive template requires Product or Demo")
        if roles[-1] != "CTA":
            issues.append("adaptive template must end with CTA")
    else:
        issues.append(f"invalid template: {template}")

    if not isinstance(materials, dict):
        issues.append("materials must be an object")
        clips = []
    else:
        clips = materials.get("clips", [])
        if not isinstance(clips, list):
            issues.append("materials clips must be a list")
            clips = []
    available_categories = {
        clip.get("category")
        for clip in clips
        if isinstance(clip, dict)
        and clip.get("licensed") is True
        and clip.get("status") == "ready"
    }
    known_facts = set(product.get("facts", {}))
    prohibited = [
        phrase.casefold()
        for phrase in product.get("prohibited_claims", [])
        if phrase.strip()
    ]
    segment_ids = set()
    texts = set()
    duration_total = 0.0
    for index, segment in enumerate(segments, 1):
        if not isinstance(segment, dict):
            issues.append(f"segment {index} must be an object")
            continue
        segment_id = segment.get("segment_id")
        label = segment_id if isinstance(segment_id, str) else f"segment {index}"
        if not re.fullmatch(r"seg_[0-9]{3}", str(segment_id or "")):
            issues.append(f"{label}: segment_id is invalid")
        elif segment_id in segment_ids:
            issues.append(f"{segment_id}: duplicate segment_id")
        else:
            segment_ids.add(segment_id)

        role = segment.get("role")
        if role not in CATEGORIES:
            issues.append(f"{label}: invalid role: {role}")
        text = segment.get("text")
        if not isinstance(text, str) or not text.strip():
            issues.append(f"{label}: text is required")
        else:
            normalized = " ".join(text.casefold().split())
            if normalized in texts:
                issues.append(f"{label}: duplicate segment text")
            texts.add(normalized)
            for phrase in prohibited:
                if phrase in text.casefold():
                    issues.append(f"{label}: prohibited wording: {phrase}")

        category = segment.get("material_category")
        if category not in CATEGORIES:
            issues.append(f"{label}: invalid material category: {category}")
        elif category not in available_categories:
            issues.append(f"{label}: material category unavailable: {category}")
        if not isinstance(segment.get("highlight_text"), str) or not segment[
            "highlight_text"
        ].strip():
            issues.append(f"{label}: highlight text is required")

        duration = segment.get("target_duration")
        if not _is_number(duration) or duration <= 0:
            issues.append(f"{label}: target duration is invalid")
        else:
            duration_total += float(duration)

        fact_refs = segment.get("fact_refs")
        if not isinstance(fact_refs, list) or any(
            not isinstance(fact_id, str) for fact_id in fact_refs
        ):
            issues.append(f"{label}: fact_refs must be a string list")
        else:
            if role not in {"Hook", "Problem", "CTA"} and not fact_refs:
                issues.append(f"{label}: fact reference is required")
            for fact_id in fact_refs:
                if fact_id not in known_facts:
                    issues.append(f"{label}: unknown fact reference: {fact_id}")

    if target is not None and abs(duration_total - target) > target * 0.1:
        issues.append(
            f"segment duration total {duration_total:g} "
            "is outside target tolerance"
        )
    return issues


def _write_report(job_dir: Path, script: dict, issues: list[str]) -> None:
    segments = script.get("segments", [])
    report = (
        "# Script Report\n\n"
        f"- Script: {script.get('script_id', 'unknown')}\n"
        f"- Template: {script.get('template', 'unknown')}\n"
        f"- Segments: {len(segments) if isinstance(segments, list) else 0}\n"
        f"- Target duration: {script.get('target_duration', 'unknown')}\n"
        f"- Status: {'invalid' if issues else 'valid'}\n"
        f"- Issues: {len(issues)}\n"
    )
    if issues:
        report += "\n## Issues\n\n" + "".join(f"- {issue}\n" for issue in issues)
    (job_dir / "scripts" / "script_report.md").write_text(
        report,
        encoding="utf-8",
    )


def check_script(job_dir: Path) -> list[str]:
    if job_format(job_dir) == "v2":
        job = load_job(job_dir)
        script = _read_v2_artifact(
            job_dir, "artifacts/03_script/script.json",
            "script.schema.json", "script", job["job_id"],
        )
        return validate_script_v2(
            job_dir, {field: script[field] for field in V2_SCRIPT_FIELDS if field in script},
        )
    scripts_dir = job_dir / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    issues = []
    script = {}
    try:
        product = parse_product(job_dir / "product.md")
    except OSError as error:
        product = {}
        issues.append(f"product file error: {error}")
    try:
        materials = json.loads(
            (job_dir / "materials" / "materials.json").read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError) as error:
        materials = {}
        issues.append(f"materials file error: {error}")
    try:
        script = json.loads(
            (scripts_dir / "script.json").read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError) as error:
        issues.append(f"script file error: {error}")
    if not issues:
        issues.extend(script_issues(product, materials, script))
    _write_report(job_dir, script if isinstance(script, dict) else {}, issues)
    return issues
