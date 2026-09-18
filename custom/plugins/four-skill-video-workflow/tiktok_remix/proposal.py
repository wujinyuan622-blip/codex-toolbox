"""Deterministic validation and publishing for a Stage 2 proposal candidate."""
from __future__ import annotations

import json
from pathlib import Path

from .framework import (
    job_file, load_job, load_skill2_inputs, regular_file, schema_matches,
    sha256_path, utc_now,
)
from .io import atomic_write_json, atomic_write_text
from .material_standardizer_v2 import downstream_eligible
from .review import approval_is_current
from .scripts import CATEGORIES, STRUCTURES


_FIELDS = {
    "version", "proposal_id", "language", "target_duration_us", "cta",
    "fact_refs", "claims", "required_visuals", "runtime_locks",
    "structure_id", "structure_reason", "localized_copy",
}
_GATE_01_UNUSED_RUNTIME_KEYS = {"hyperframes", "capcut"}
_GATE_01_UNUSED_RUNTIME = "not_used_gate_01"
_TEST_CTA = "Shop now"
_ROLE_ORDER = ("Hook", "Problem", "Product", "Demo", "Result", "Proof", "Offer", "CTA")
_STRUCTURE_REQUIREMENTS = {
    "problem_sales": ("Problem", "Product", "Demo"),
    "result_first": ("Result", "Problem", "Product", "Demo"),
    "demo_first": ("Demo", "Product"),
    "proof_first": ("Proof", "Problem", "Product", "Demo"),
    "offer_first": ("Offer", "Product", "Demo"),
    "ugc_story": ("Problem", "Product", "Demo"),
    "comparison": ("Problem", "Product", "Proof"),
    "listicle": ("Product", "Demo"),
}


def _read_object(path: Path, label: str) -> dict:
    try:
        payload = json.loads(regular_file(path, label).read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid {label}") from error
    if not isinstance(payload, dict):
        raise ValueError(f"invalid {label}")
    return payload


def _candidate_capacity(materials: dict) -> dict:
    capacity = {}
    for candidate in materials.get("candidates", []):
        if not downstream_eligible(candidate):
            continue
        category = candidate.get("primary_use")
        if category in CATEGORIES:
            capacity[category] = capacity.get(category, 0) + 1
    return capacity


def _capacity_row(name: str, entries: list[dict], variant_count: int) -> dict:
    qualified = [entry for entry in entries if entry.get("visually_qualified") is True]
    ranges = {(entry["source_id"], entry["start_us"], entry["end_us"]) for entry in qualified}
    sources = {entry["source_id"] for entry in qualified}
    subjects = {entry["facets"]["subject_variant"] for entry in qualified}
    missing_ranges = max(0, variant_count - len(ranges))
    return {
        name: name.split(":", 1)[-1],
        "visually_qualified_count": len(qualified),
        "unique_source_count": len(sources),
        "unique_range_count": len(ranges),
        "unique_subject_variant_count": len(subjects),
        "estimated_source_reuse": max(0, variant_count - len(sources)),
        "estimated_exact_range_reuse": missing_ranges,
        "reuse_pressure": "blocking" if not ranges else "high" if missing_ranges else "low",
    }


def summarize_material_capabilities(
    inputs: dict, *, job_id: str, variant_count: int, generated_at: str,
) -> dict:
    """Summarize only Gate 1-B-qualified exact ranges for structure routing."""
    entries = inputs["artifacts"]["purpose_match_index"]["entries"]
    by_role = {
        role: [entry for entry in entries if entry["facets"]["primary_use"] == role]
        for role in _ROLE_ORDER
    }
    dimensions: dict[str, list[dict]] = {}
    for entry in entries:
        facets = entry["facets"]
        names = {
            f"primary_use:{facets['primary_use']}",
            f"micro_use:{facets['micro_use']}",
            f"identity:{facets['identity_status']}",
            *(f"body_part:{value}" for value in facets["body_parts"]),
            *(f"action:{value}" for value in facets["actions"]),
        }
        if facets["brand_readable"]:
            names.add("readability:brand")
        if facets["product_name_readable"]:
            names.add("readability:product_name")
        for name in names:
            dimensions.setdefault(name, []).append(entry)
    role_capacity = [
        _capacity_row("role", by_role[role], variant_count) | {"role": role}
        for role in _ROLE_ORDER
    ]
    dimension_capacity = [
        _capacity_row("dimension", dimensions[name], variant_count) | {"dimension": name}
        for name in sorted(dimensions)
        if any(entry.get("visually_qualified") is True for entry in dimensions[name])
    ]
    revisions = [
        inputs["artifacts"][name]["revision"]
        for name in (
            "purpose_match_index", "replacement_pools", "material_coverage",
            "material_gap_report",
        )
    ]
    return {
        "schema_version": "1.0.0", "artifact_id": "material_capability_summary",
        "job_id": job_id, "revision": max(revisions), "generated_at": generated_at,
        "produced_by": {"stage": "02_proposal", "module": "tiktok-script-builder", "version": "2.1.0"},
        "input_refs": [
            {"ref_type": "artifact", "ref_id": name, "revision": inputs["artifacts"][name]["revision"]}
            for name in (
                "purpose_match_index", "replacement_pools", "material_coverage",
                "material_gap_report",
            )
        ],
        "extensions": {}, "version": "1.0", "variant_count": variant_count,
        "role_capacity": role_capacity, "dimension_capacity": dimension_capacity,
        "replacement_pool_count": len(inputs["artifacts"]["replacement_pools"]["pools"]),
        "gaps": inputs["artifacts"]["material_gap_report"]["gaps"],
    }


def rank_structure_routes(
    inputs: dict, summary: dict, *, target_duration_us: int, generated_at: str,
) -> dict:
    """Evaluate all fixed structures and return the deterministic top three."""
    capacity = {row["role"]: row for row in summary["role_capacity"]}
    approved_facts = [
        fact for fact in inputs["product_facts"].get("facts", [])
        if fact.get("status") == "approved"
    ]
    fact_categories = {fact.get("category") for fact in approved_facts}
    evaluations = []
    for order, (structure_id, roles) in enumerate(STRUCTURES.items()):
        required = _STRUCTURE_REQUIREMENTS[structure_id]
        reasons = [
            f"missing material:{role}"
            for role in required if capacity[role]["visually_qualified_count"] == 0
        ]
        if not approved_facts:
            reasons.append("missing approved product fact")
        if structure_id == "result_first" and "effect" not in fact_categories:
            reasons.append("missing Result fact evidence")
        if structure_id in {"proof_first", "comparison"} and capacity["Proof"]["visually_qualified_count"] == 0:
            reasons.append("missing Proof evidence")
        if structure_id == "offer_first" and "promotion" not in fact_categories:
            reasons.append("missing Offer fact evidence")
        if target_duration_us < len(roles) * 2_500_000:
            reasons.append("target duration too short")
        support = [{
            "role": role, "required": 1,
            "available": capacity[role]["visually_qualified_count"],
        } for role in required]
        pressure_rank = {"low": 0, "high": 1, "blocking": 2}
        pressure = max(
            (capacity[role]["reuse_pressure"] for role in required),
            key=pressure_rank.get,
        )
        score = 100 - order - 15 * sum(
            capacity[role]["reuse_pressure"] != "low" for role in required
        )
        evaluations.append({
            "structure_id": structure_id, "role_order": list(roles),
            "eligible": not reasons, "score": max(0, score),
            "fact_support": {
                "approved_fact_count": len(approved_facts),
                "required_categories": [
                    category for category in (
                        "effect" if structure_id == "result_first" else None,
                        "promotion" if structure_id == "offer_first" else None,
                    ) if category
                ],
            },
            "material_support": support, "risks": reasons,
            "expected_duration_us": target_duration_us,
            "reuse_pressure": pressure,
            "reason": "formal facts and exact-shot capacity support this route" if not reasons else "; ".join(reasons),
        })
    eligible = sorted(
        (row for row in evaluations if row["eligible"]),
        key=lambda row: (-row["score"], list(STRUCTURES).index(row["structure_id"])),
    )[:3]
    candidates = [{**row, "rank": rank} for rank, row in enumerate(eligible, 1)]
    excluded = [
        {"structure_id": row["structure_id"], "reasons": row["risks"]}
        for row in evaluations if not row["eligible"]
    ]
    return {
        "schema_version": "1.0.0", "artifact_id": "structure_routes",
        "job_id": summary["job_id"], "revision": summary["revision"],
        "generated_at": generated_at,
        "produced_by": {"stage": "02_proposal", "module": "tiktok-script-builder", "version": "2.1.0"},
        "input_refs": [{
            "ref_type": "artifact", "ref_id": "material_capability_summary",
            "revision": summary["revision"],
        }],
        "extensions": {}, "version": "1.0",
        "target_duration_us": target_duration_us,
        "evaluations": evaluations, "candidates": candidates, "excluded": excluded,
    }


def validate_structure_selection(proposal: dict, routes: dict) -> list[str]:
    structure_id = proposal.get("structure_id")
    if not isinstance(structure_id, str) or not structure_id:
        return ["structure_id is required for formal Skill 2 routing"]
    ranked = {row.get("structure_id") for row in routes.get("candidates", []) if isinstance(row, dict)}
    if structure_id not in ranked:
        return [f"selected structure is not a current ranked candidate: {structure_id}"]
    return []


def _brief_cta(job_dir: Path, job: dict, brief: dict):
    cta = brief.get("cta")
    if isinstance(cta, str) and cta.strip():
        return cta
    if job.get("test_mode") is not True or not str(brief.get("language", "")).lower().startswith("en"):
        return cta
    from .state import require_approval_actor
    controller = job.get("extensions", {}).get("test_controller", {})
    require_approval_actor(
        job_dir,
        {"type": controller.get("type"), "name": controller.get("name")},
        controller.get("comment"),
    )
    return _TEST_CTA


def _test_plan_a(job_dir: Path, job: dict, brief: dict, inputs: dict, routes: dict) -> dict:
    from .state import require_approval_actor

    controller = job.get("extensions", {}).get("test_controller", {})
    require_approval_actor(
        job_dir,
        {"type": controller.get("type"), "name": controller.get("name")},
        controller.get("comment"),
    )
    try:
        route = routes["candidates"][0]
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("test-mode Plan A candidate is unavailable") from error
    facts = [
        fact["fact_id"] for fact in inputs["product_facts"]["facts"]
        if fact.get("status") == "approved"
    ]
    claims = [
        claim["claim"] for claim in inputs["claim_policy"]["claims"]
        if claim.get("status") == "allowed"
    ]
    cta = _brief_cta(job_dir, job, brief)
    if not isinstance(cta, str) or not cta.strip():
        raise ValueError("test-mode auto proposal requires brief.cta")
    return {
        "version": "1.0", "proposal_id": "proposal_001",
        "structure_id": route["structure_id"],
        "structure_reason": "Plan A selected by codex_e2e_test (NON_PRODUCTION_SIMULATION).",
        "language": brief["language"], "target_duration_us": brief["target_duration_us"],
        "cta": cta, "fact_refs": facts, "claims": claims,
        "localized_copy": [
            {"text": "Watch this.", "fact_refs": []},
            {"text": "Watch this", "fact_refs": []},
            {"text": "Take a closer look.", "fact_refs": []},
            {"text": "Closer look", "fact_refs": []},
        ],
        "required_visuals": [
            {"category": role, "minimum": 1}
            for role in _STRUCTURE_REQUIREMENTS[route["structure_id"]]
        ],
        "runtime_locks": job["runtimes"],
    }


def _route_review(summary: dict, routes: dict) -> str:
    capacities = "".join(
        f'<tr><td>{row["role"]}</td><td>{row["visually_qualified_count"]}</td>'
        f'<td>{row["unique_source_count"]}</td><td>{row["unique_range_count"]}</td>'
        f'<td>{row["reuse_pressure"]}</td></tr>'
        for row in summary["role_capacity"]
    )
    candidates = "".join(
        f'<article><h2>#{row["rank"]} {row["structure_id"]}</h2>'
        f'<p>得分 {row["score"]} · 复用压力 {row["reuse_pressure"]} · '
        f'预计时长 {row["expected_duration_us"] / 1_000_000:g} 秒</p>'
        f'<p>{row["reason"]}</p></article>'
        for row in routes["candidates"]
    ) or "<p>当前事实或精确镜头容量不足，没有可选固定结构。</p>"
    excluded = "".join(
        f'<li>{row["structure_id"]}：{"；".join(row["reasons"])}</li>'
        for row in routes["excluded"]
    ) or "<li>无</li>"
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>Skill 2 结构候选</title>
<style>body{{font:14px/1.5 sans-serif;max-width:1100px;margin:auto;padding:24px}}table{{border-collapse:collapse;width:100%}}th,td,article{{border:1px solid #ddd;padding:10px}}article{{margin:12px 0;border-radius:8px}}</style></head><body>
<h1>Skill 2｜素材能力与结构候选</h1><p>只统计 Gate 1-B 已采用且实际画面合格的精确区间；不扫描原始素材目录。</p>
<h2>素材能力摘要</h2><table><thead><tr><th>角色</th><th>合格镜头</th><th>来源</th><th>精确区间</th><th>十条复用压力</th></tr></thead><tbody>{capacities}</tbody></table>
<h2>排名候选</h2>{candidates}<h2>排除结构</h2><ul>{excluded}</ul>
<p>人工选择后，将 <code>structure_id</code> 和选择理由写入 <code>inputs/proposal.json</code>；未选择前不得生成正式脚本。</p>
</body></html>'''


def build_skill2_routes(job_dir: Path) -> dict:
    """Publish the current formal Skill 2 intake summary and route candidates."""
    job_dir = Path(job_dir)
    job = load_job(job_dir)
    inputs = load_skill2_inputs(job_dir, job)
    target = job.get("target_duration_us")
    if isinstance(target, bool) or not isinstance(target, int) or target <= 0:
        brief = _read_object(job_file(job_dir, "inputs/brief.json"), "brief.json")
        target = brief.get("target_duration_us")
    if isinstance(target, bool) or not isinstance(target, int) or target <= 0:
        raise ValueError("Skill 2 target_duration_us is required")
    generated_at = utc_now()
    summary = summarize_material_capabilities(
        inputs, job_id=job["job_id"], variant_count=job["variant_count"],
        generated_at=generated_at,
    )
    routes = rank_structure_routes(
        inputs, summary, target_duration_us=target, generated_at=generated_at,
    )
    root = Path(__file__).parents[1] / "schemas"
    artifact_root = job_file(job_dir, "artifacts/02_proposal")
    staged_root = job_file(job_dir, "artifacts/02_proposal/schemas")
    for payload, name, output_name in (
        (summary, "material-capability-summary.schema.json", "material_capability_summary.json"),
        (routes, "structure-routes.schema.json", "structure_routes.json"),
    ):
        schema = _read_object(root / name, name)
        if not schema_matches(payload, schema):
            raise ValueError(f"schema validation failed: {name}")
        atomic_write_json(staged_root / name, schema)
        atomic_write_json(artifact_root / output_name, payload)
    atomic_write_text(
        job_file(job_dir, "reviews/gate_02/structure_routes.html"),
        _route_review(summary, routes),
    )
    return {"material_capability_summary": summary, "structure_routes": routes}


def _formal_route_artifacts(job_dir: Path, job_id: str) -> tuple[dict, dict]:
    values = []
    for relative, schema_name, artifact_id in (
        ("artifacts/02_proposal/material_capability_summary.json", "material-capability-summary.schema.json", "material_capability_summary"),
        ("artifacts/02_proposal/structure_routes.json", "structure-routes.schema.json", "structure_routes"),
    ):
        payload = _read_object(job_file(job_dir, relative), Path(relative).name)
        schema = _read_object(Path(__file__).parents[1] / "schemas" / schema_name, schema_name)
        if not schema_matches(payload, schema) or payload.get("artifact_id") != artifact_id or payload.get("job_id") != job_id:
            raise ValueError(f"invalid {Path(relative).name}")
        values.append(payload)
    return values[0], values[1]


def validate_proposal(job_dir: Path, proposal: dict) -> list[str]:
    """Return deterministic issues for a proposed creative direction; never write copy."""
    job_dir = Path(job_dir)
    job = load_job(job_dir)
    brief = _read_object(job_file(job_dir, "inputs/brief.json"), "brief.json")
    formal = job_file(job_dir, "inputs/skill1-input.json").is_file()
    formal_inputs = None
    if formal:
        formal_inputs = load_skill2_inputs(job_dir, job)
        summary, routes = _formal_route_artifacts(job_dir, job["job_id"])
        product = {
            "facts": [
                {**fact, "status": "verified" if fact.get("status") == "approved" else "unverified"}
                for fact in formal_inputs["product_facts"]["facts"]
            ],
            "claim_authorizations": [
                {"claim": claim["claim"], "authorized": claim["status"] == "allowed"}
                for claim in formal_inputs["claim_policy"]["claims"]
            ],
        }
        materials = None
    else:
        product = _read_object(
            job_file(job_dir, "artifacts/01_research/product_facts.json"), "product_facts.json"
        )
        materials = _read_object(
            job_file(job_dir, "artifacts/01_research/materials.json"), "materials.json"
        )
    issues = []
    if not isinstance(proposal, dict):
        return ["proposal must be an object"]
    unknown = set(proposal) - _FIELDS
    if unknown:
        issues.append(f"unknown proposal field: {sorted(unknown)[0]}")
    if proposal.get("version") != "1.0":
        issues.append("proposal version is invalid")
    if not isinstance(proposal.get("proposal_id"), str) or not proposal["proposal_id"]:
        issues.append("proposal_id is required")
    if "structure_id" in proposal and proposal.get("structure_id") not in {
        "problem_sales", "result_first", "demo_first", "proof_first",
        "offer_first", "ugc_story", "comparison", "listicle", "adaptive",
    }:
        issues.append("structure_id is invalid")
    if "structure_reason" in proposal and (
        not isinstance(proposal["structure_reason"], str)
        or not proposal["structure_reason"].strip()
    ):
        issues.append("structure_reason is required")
    if formal:
        issues.extend(validate_structure_selection(proposal, routes))
    if proposal.get("language") != brief.get("language") or not isinstance(brief.get("language"), str):
        issues.append("language does not match brief")
    duration = proposal.get("target_duration_us")
    if isinstance(duration, bool) or duration != brief.get("target_duration_us") or not isinstance(duration, int) or duration <= 0:
        issues.append("target duration does not match brief")
    expected_cta = _brief_cta(job_dir, job, brief)
    if proposal.get("cta") != expected_cta or not isinstance(expected_cta, str) or not expected_cta:
        issues.append("cta does not match brief")
    runtime_locks = proposal.get("runtime_locks")
    job_runtimes = job.get("runtimes")
    if not isinstance(runtime_locks, dict) or not isinstance(job_runtimes, dict) or set(runtime_locks) != set(job_runtimes):
        issues.append("runtime locks do not match job")
    else:
        for key, value in runtime_locks.items():
            if value == job_runtimes[key]:
                continue
            if key in _GATE_01_UNUSED_RUNTIME_KEYS and value == _GATE_01_UNUSED_RUNTIME:
                continue
            issues.append("runtime locks do not match job")
            break

    known_facts = {
        item.get("fact_id"): item.get("status")
        for item in product.get("facts", []) if isinstance(item, dict)
    }
    fact_refs = proposal.get("fact_refs")
    if not isinstance(fact_refs, list) or not fact_refs or any(not isinstance(value, str) for value in fact_refs):
        issues.append("fact_refs must be a non-empty string list")
    else:
        for fact_id in fact_refs:
            if fact_id not in known_facts:
                issues.append(f"unknown fact reference: {fact_id}")
            elif known_facts[fact_id] != "verified":
                issues.append(f"fact is not verified: {fact_id}")

    allowed_claims = {
        " ".join(item.get("claim", "").casefold().split())
        for item in product.get("claim_authorizations", [])
        if isinstance(item, dict) and item.get("authorized") is True
    }
    claims = proposal.get("claims")
    if not isinstance(claims, list) or any(not isinstance(value, str) or not value.strip() for value in claims):
        issues.append("claims must be a string list")
    else:
        for claim in claims:
            if " ".join(claim.casefold().split()) not in allowed_claims:
                issues.append(f"claim is prohibited: {claim}")

    required_visuals = proposal.get("required_visuals")
    requirements = {}
    if not isinstance(required_visuals, list) or not required_visuals:
        issues.append("required_visuals must be a non-empty list")
    else:
        for visual in required_visuals:
            if not isinstance(visual, dict) or set(visual) != {"category", "minimum"}:
                issues.append("invalid required visual")
                continue
            category, minimum = visual.get("category"), visual.get("minimum")
            if category not in CATEGORIES or not isinstance(minimum, int) or isinstance(minimum, bool) or minimum < 1:
                issues.append("invalid required visual")
                continue
            requirements[category] = requirements.get(category, 0) + minimum
    capacity = (
        {row["role"]: row["visually_qualified_count"] for row in summary["role_capacity"]}
        if formal else _candidate_capacity(materials)
    )
    for category, minimum in requirements.items():
        if capacity.get(category, 0) < minimum:
            issues.append(f"material capacity missing: {category}")
    return issues


def run_proposal_stage(job_dir: Path) -> dict:
    """Validate and atomically publish the job-local Stage 2 candidate."""
    job_dir = Path(job_dir)
    if not approval_is_current(job_dir, "gate_01"):
        raise ValueError("gate_01 approval is not current")
    job = load_job(job_dir)
    formal = job_file(job_dir, "inputs/skill1-input.json").is_file()
    route_outputs = build_skill2_routes(job_dir) if formal else None
    proposal_path = job_file(job_dir, "inputs/proposal.json")
    if formal and job.get("test_mode") is True and not proposal_path.exists():
        candidate = _test_plan_a(
            job_dir, job,
            _read_object(job_file(job_dir, "inputs/brief.json"), "brief.json"),
            load_skill2_inputs(job_dir, job),
            route_outputs["structure_routes"],
        )
        atomic_write_json(proposal_path, candidate)
    else:
        candidate = _read_object(proposal_path, "proposal.json")
    issues = validate_proposal(job_dir, candidate)
    if issues:
        raise ValueError("; ".join(issues))
    output_path = job_file(job_dir, "artifacts/02_proposal/proposal.json")
    revision = 1
    if output_path.exists():
        revision = int(_read_object(output_path, "proposal artifact").get("revision", 0)) + 1
    product = _read_object(job_file(job_dir, "artifacts/01_research/product_facts.json"), "product_facts.json")
    materials = _read_object(job_file(job_dir, "artifacts/01_research/materials.json"), "materials.json")
    if formal:
        formal_inputs = load_skill2_inputs(job_dir, job)
        summary, routes = route_outputs["material_capability_summary"], route_outputs["structure_routes"]
        input_refs = [
            {"ref_type": "artifact", "ref_id": "product_facts_ref", "revision": formal_inputs["artifacts"]["product_facts_ref"]["revision"]},
            {"ref_type": "artifact", "ref_id": "materials", "revision": formal_inputs["artifacts"]["materials"]["revision"]},
            {"ref_type": "artifact", "ref_id": "material_capability_summary", "revision": summary["revision"]},
            {"ref_type": "artifact", "ref_id": "structure_routes", "revision": routes["revision"]},
        ]
    else:
        input_refs = [
            {"ref_type": "artifact", "ref_id": "product_facts", "revision": product["revision"]},
            {"ref_type": "artifact", "ref_id": "materials", "revision": materials["revision"]},
        ]
    artifact = {
        "schema_version": "1.0.0", "artifact_id": "proposal", "job_id": job["job_id"],
        "revision": revision, "generated_at": utc_now(),
        "produced_by": {"stage": "02_proposal", "module": "tiktok-script-builder", "version": "2.0.0"},
        "input_refs": input_refs, "extensions": {}, **candidate,
    }
    schema_path = Path(__file__).parents[1] / "schemas/proposal.schema.json"
    schema = _read_object(schema_path, "proposal schema")
    if not schema_matches(artifact, schema):
        raise ValueError("schema validation failed: proposal.schema.json")
    staged_schema = job_file(job_dir, "artifacts/02_proposal/schemas/proposal.schema.json")
    atomic_write_json(staged_schema, schema)
    atomic_write_json(output_path, artifact)
    output = {
        "artifact_id": "proposal", "revision": revision,
        "path": "artifacts/02_proposal/proposal.json", "sha256": sha256_path(output_path),
    }
    report_path = job_file(job_dir, "reviews/gate_02/02_proposal.validation.json")
    evidence = [{
            "path": output["path"], "sha256": output["sha256"],
            "schema_path": "artifacts/02_proposal/schemas/proposal.schema.json",
            "schema_sha256": sha256_path(staged_schema), "media": "not_applicable",
        }]
    outputs = [output]
    if formal:
        outputs = []
        evidence = []
        for artifact_id, filename, schema_name in (
            ("material_capability_summary", "material_capability_summary.json", "material-capability-summary.schema.json"),
            ("structure_routes", "structure_routes.json", "structure-routes.schema.json"),
        ):
            path = job_file(job_dir, f"artifacts/02_proposal/{filename}")
            item = {"artifact_id": artifact_id, "revision": route_outputs[artifact_id]["revision"], "path": f"artifacts/02_proposal/{filename}", "sha256": sha256_path(path)}
            outputs.append(item)
            schema_relative = f"artifacts/02_proposal/schemas/{schema_name}"
            evidence.append({"path": item["path"], "sha256": item["sha256"], "schema_path": schema_relative, "schema_sha256": sha256_path(job_file(job_dir, schema_relative)), "media": "not_applicable"})
        outputs.append(output)
        evidence.append({"path": output["path"], "sha256": output["sha256"], "schema_path": "artifacts/02_proposal/schemas/proposal.schema.json", "schema_sha256": sha256_path(staged_schema), "media": "not_applicable"})
    report = {"stage_id": "02_proposal", "status": "passed", "outputs": evidence}
    atomic_write_json(report_path, report)
    return {
        "status": "completed", "outputs": outputs,
        "validation": {"status": "passed", "report_path": "reviews/gate_02/02_proposal.validation.json", "report_sha256": sha256_path(report_path)},
    }
