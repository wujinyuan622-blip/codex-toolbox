from __future__ import annotations
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import time
from fractions import Fraction
from html import escape
from pathlib import Path

from tiktok_remix.framework import (
    job_file as _job_file,
    job_format,
    load_job as _job,
    load_research_inputs as _research_inputs,
    material_layout,
    regular_file as _regular_file,
    schema_matches as _schema_ok,
    sha256_path as _sha256,
    utc_now as _now,
    validate_job,
    verified_manifest_file as _verified_manifest_file,
)
from tiktok_remix.io import atomic_write_json, atomic_write_text, validate_video_file
from tiktok_remix.material_standardizer_v2 import (
    ASSET_CATEGORIES,
    classify_asset,
    classify_shot,
    classify_segment as classify_segment_v2,
)


MEDIA_EXTENSIONS = {".mov", ".mp4", ".m4v"}
PREVIEW_CACHE_VERSION = "v1"
CATEGORIES = {
    "Hook",
    "Problem",
    "Product",
    "Demo",
    "Result",
    "Proof",
    "Offer",
    "CTA",
}
REQUIRED_CLIP_FIELDS = {
    "clip_id",
    "candidate_id",
    "file",
    "source_file",
    "source_start",
    "source_end",
    "category",
    "suggested_category",
    "category_confidence",
    "tags",
    "quality_score",
    "quality_issues",
    "crop_mode",
    "crop_confidence",
    "review_status",
    "duration",
    "width",
    "height",
    "fps",
    "has_audio",
    "sha256",
    "licensed",
    "status",
    "issues",
    "usage_count",
}
CATEGORY_KEYWORDS = (
    ("掉发", "Problem"),
    ("洗头", "Demo"),
    ("泡泡", "Demo"),
    ("好头发", "Result"),
    ("赞扬", "Proof"),
    ("医生推荐", "Proof"),
    ("存货", "Product"),
    ("空瓶", "Product"),
    ("原材料", "Product"),
)


def _write_json(path: Path, payload: dict) -> None:
    atomic_write_json(path, payload)


def require_binary(name: str) -> None:
    if not shutil.which(name):
        raise RuntimeError(f"{name} not found on PATH")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_classified_library(view_root: Path, assets: list, source_paths: dict) -> dict:
    """Create a read-only semantic view with symlinks; never copy source bytes."""
    view_root = Path(view_root)
    if view_root.exists():
        raise FileExistsError("classified library already exists")
    asset_ids = [asset.get("source_id") for asset in assets]
    if any(not isinstance(source_id, str) or re.fullmatch(r"[A-Za-z0-9_-]+", source_id) is None for source_id in asset_ids):
        raise ValueError("invalid classified source id")
    if len(asset_ids) != len(set(asset_ids)) or set(asset_ids) != set(source_paths):
        raise ValueError("classified library source set mismatch")
    view_root.mkdir(parents=True)
    categories = {category: [] for category in sorted(ASSET_CATEGORIES)}
    for category in categories:
        (view_root / category).mkdir()
    for asset in assets:
        source_id = asset["source_id"]
        source = _regular_file(Path(source_paths[source_id]), "classified source").resolve()
        expected = (asset["size_bytes"], asset["source_mtime_ns"], asset["source_sha256"])
        observed = (source.stat().st_size, source.stat().st_mtime_ns, _sha256(source))
        if observed != expected:
            raise ValueError("classified source integrity mismatch")
        filename = f"{source_id}__{Path(asset['source_file']).name}"
        for category in asset["categories"]:
            if category not in categories:
                raise ValueError("invalid classified library category")
            link = view_root / category / filename
            link.symlink_to(source)
            categories[category].append({
                "source_id": source_id,
                "source_file": asset["source_file"],
                "category": category,
                "link_path": link.relative_to(view_root.parent).as_posix(),
                "target_sha256": asset["source_sha256"],
            })
        if (source.stat().st_size, source.stat().st_mtime_ns, _sha256(source)) != expected:
            raise ValueError("classified source changed while building view")
    return {"source_count": len(assets), "categories": categories}


def _research_group_pairs(job_dir: Path, staging: Path) -> tuple:
    return (
        (staging / "artifacts", _job_file(job_dir, "artifacts/01_research")),
        (staging / "reviews", _job_file(job_dir, "reviews/gate_01")),
        (staging / "assets", _job_file(job_dir, "assets/materials")),
    )


def _transaction_record(staging: Path) -> Path:
    return staging / "transaction.json"


def _load_transaction(staging: Path) -> dict:
    path = _regular_file(_transaction_record(staging), "research transaction")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(payload, dict)
        or payload.get("kind") != "research_group_v1"
        or not isinstance(payload.get("old_moved"), list)
        or not isinstance(payload.get("new_moved"), list)
        or len(payload["old_moved"]) != 3
        or len(payload["new_moved"]) != 3
        or any(not isinstance(value, bool) for value in payload["old_moved"] + payload["new_moved"])
    ):
        raise ValueError("invalid research transaction")
    return payload


def rollback_research_transaction(job_dir: Path, transaction: dict) -> None:
    staging = _job_file(job_dir, transaction.get("staging"))
    payload = _load_transaction(staging)
    pairs = _research_group_pairs(job_dir, staging)
    backup = staging / ".backup"
    try:
        for index in reversed(range(len(pairs))):
            _, destination = pairs[index]
            if payload["new_moved"][index] and destination.exists():
                shutil.rmtree(destination)
            if payload["new_moved"][index]:
                payload["new_moved"][index] = False
                atomic_write_json(_transaction_record(staging), payload)
            if payload["old_moved"][index]:
                old = backup / str(index)
                if not old.exists():
                    if destination.exists():
                        payload["old_moved"][index] = False
                        atomic_write_json(_transaction_record(staging), payload)
                        continue
                    raise RuntimeError(f"research rollback backup missing: {backup}")
                os.replace(old, destination)
                payload["old_moved"][index] = False
                atomic_write_json(_transaction_record(staging), payload)
    except Exception as error:
        raise RuntimeError(f"research rollback failed; backup preserved at {backup}: {error}") from error
    shutil.rmtree(staging)


def commit_research_transaction(job_dir: Path, transaction: dict) -> None:
    staging = _job_file(job_dir, transaction.get("staging"))
    _load_transaction(staging)
    shutil.rmtree(staging)


def _recover_or_isolate_staging(job_dir: Path, staging: Path) -> None:
    if not staging.exists():
        return
    transaction_path = staging / "transaction.json"
    if transaction_path.exists():
        rollback_research_transaction(
            job_dir, {"staging": "state/staging/01_research"}
        )
        return
    quarantine = staging.with_name(f"01_research.crash.{time.time_ns()}")
    os.replace(staging, quarantine)


def _publish_research_group(job_dir: Path, staging: Path) -> dict:
    pairs = _research_group_pairs(job_dir, staging)
    backup = staging / ".backup"
    backup.mkdir()
    transaction = {
        "kind": "research_group_v1",
        "old_moved": [False, False, False],
        "new_moved": [False, False, False],
    }
    atomic_write_json(_transaction_record(staging), transaction)
    try:
        for index, (_, destination) in enumerate(pairs):
            if destination.exists():
                transaction["old_moved"][index] = True
                atomic_write_json(_transaction_record(staging), transaction)
                os.replace(destination, backup / str(index))
        for index, (source, destination) in enumerate(pairs):
            transaction["new_moved"][index] = True
            atomic_write_json(_transaction_record(staging), transaction)
            os.replace(source, destination)
    except Exception as error:
        try:
            rollback_research_transaction(
                job_dir, {"staging": "state/staging/01_research"}
            )
        except Exception as rollback_error:
            raise rollback_error from error
        raise
    return {"kind": "research_group_v1", "staging": "state/staging/01_research"}


class InvalidContactSheetError(ValueError):
    pass


def _research_candidate(
    source: dict,
    path: Path,
    metadata: dict,
    decision_key: str,
    start_us: int,
    end_us: int,
    render,
    decision: dict,
    staged_sheet: Path,
    final_sheet: str,
) -> dict:
    render(path, staged_sheet, start_us / 1_000_000, end_us / 1_000_000)
    if not staged_sheet.is_file() or staged_sheet.is_symlink():
        raise RuntimeError("contact sheet not created")
    try:
        validate_video_file(staged_sheet)
    except (OSError, ValueError) as error:
        raise InvalidContactSheetError(f"invalid contact sheet: {error}") from error
    source_id = source["source_id"]
    quality_score = decision.get("quality_score")
    mismatch = decision.get("product_mismatch") is True
    risks = ["claim_not_authorized"]
    if mismatch:
        risks.append("product_mismatch")
    candidate_id = "candidate_" + hashlib.sha256(decision_key.encode()).hexdigest()[:16]
    return {
        "candidate_id": candidate_id,
        "decision_key": decision_key,
        "source_id": source_id,
        "source_file": source.get("source_relative_path", path.name),
        "start_us": start_us,
        "end_us": end_us,
        "duration_us": end_us - start_us,
        "contact_sheet": final_sheet,
        "primary_use": decision.get("primary_use", suggest_category(source["source_relative_path"])),
        "tags": decision.get("tags", []),
        "visible_reasons": decision.get("visible_reasons", []),
        "quality_score": quality_score,
        "priority": decision.get("priority", "normal"),
        "risk_labels": risks,
        "selection_status": "ineligible" if mismatch else "pending_review",
        "claim_authorized": False,
        "width": metadata["width"],
        "height": metadata["height"],
        "fps": metadata["fps"],
        "has_audio": metadata["has_audio"],
    }


def render_shot_preview_bundle(
    source: Path, output_dir: Path, start: float, end: float, is_image: bool
) -> None:
    """Render auditable first/middle/last frames and a short silent preview."""
    output_dir.mkdir(parents=True, exist_ok=True)
    duration = max(0.1, end - start)
    timestamps = [start + duration * fraction for fraction in (0.15, 0.5, 0.85)]
    for name, timestamp in zip(("first.jpg", "middle.jpg", "last.jpg"), timestamps):
        command = ["ffmpeg", "-v", "error", "-y"]
        if not is_image:
            command.extend(["-ss", _seconds(timestamp)])
        command.extend(["-i", str(source), "-frames:v", "1", str(output_dir / name)])
        _run_ffmpeg(command)
    preview = output_dir / "preview.mp4"
    if is_image:
        command = [
            "ffmpeg", "-v", "error", "-y", "-loop", "1", "-i", str(source),
            "-t", _seconds(min(duration, 2.0)), "-vf", "scale=720:-2", "-an",
            "-pix_fmt", "yuv420p", str(preview),
        ]
    else:
        command = [
            "ffmpeg", "-v", "error", "-y", "-ss", _seconds(start), "-i", str(source),
            "-t", _seconds(min(duration, 2.0)), "-vf", "scale=720:-2", "-an",
            "-pix_fmt", "yuv420p", str(preview),
        ]
    _run_ffmpeg(command)
    for name in ("first.jpg", "middle.jpg", "last.jpg", "preview.mp4"):
        path = output_dir / name
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError(f"shot preview not created: {name}")


def _validated_shot_boundaries(extensions: dict, source_ids: set[str]) -> dict[str, list[int]]:
    boundaries = extensions.get("shot_boundaries_us", {})
    if not isinstance(boundaries, dict):
        raise ValueError("shot_boundaries_us must be an object")
    unknown = set(boundaries) - source_ids
    if unknown:
        raise ValueError(f"unknown shot boundary source: {sorted(unknown)[0]}")
    for source_id, values in boundaries.items():
        if (
            not isinstance(values, list)
            or any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in values)
            or values != sorted(set(values))
        ):
            raise ValueError(f"invalid shot boundaries: {source_id}")
    return boundaries


def _shot_ranges(duration: float, boundaries_us: list[int], detected_cuts: list[float]) -> list[tuple[int, int]]:
    duration_us = round(duration * 1_000_000)
    if boundaries_us:
        if boundaries_us[-1] >= duration_us:
            raise ValueError("shot boundary outside source duration")
        values = [0, *boundaries_us, duration_us]
        return list(zip(values, values[1:]))
    ranges = [
        (round(item["start"] * 1_000_000), round(item["end"] * 1_000_000))
        for item in normalize_segments(duration, detected_cuts)
    ]
    if ranges:
        ranges[-1] = (ranges[-1][0], duration_us)
    return ranges


def _shot_rows(candidates: list[dict], observations: dict, preview_paths: dict) -> list[dict]:
    known = {candidate["decision_key"] for candidate in candidates}
    if not isinstance(observations, dict):
        raise ValueError("shot_observations must be an object")
    unknown = set(observations) - known
    if unknown:
        raise ValueError(f"unknown shot observation: {sorted(unknown)[0]}")
    rows = []
    for candidate in candidates:
        shot_id = "shot_" + hashlib.sha256(candidate["decision_key"].encode()).hexdigest()[:16]
        classification = classify_shot(observations.get(candidate["decision_key"]))
        if candidate["selection_status"] == "ineligible":
            classification["adoption"] = {
                "status": "ineligible", "reason": "candidate_product_mismatch",
                "restrictions": ["product_mismatch"],
            }
        previews = {
            "contact_sheet": candidate["contact_sheet"],
            "first_frame": None, "middle_frame": None, "last_frame": None,
            "short_preview": None,
        }
        previews.update(preview_paths.get(candidate["decision_key"], {}))
        rows.append({
            "shot_id": shot_id, "candidate_id": candidate["candidate_id"],
            "decision_key": candidate["decision_key"], "source_id": candidate["source_id"],
            "source_file": candidate["source_file"], "start_us": candidate["start_us"],
            "end_us": candidate["end_us"], "duration_us": candidate["duration_us"],
            "adjacent_shots": {"previous": None, "next": None}, "previews": previews,
            **classification, "review_status": "pending_review",
            "eligible_for_downstream": False,
        })
    by_source: dict[str, list[dict]] = {}
    for row in rows:
        by_source.setdefault(row["source_id"], []).append(row)
    for source_rows in by_source.values():
        source_rows.sort(key=lambda item: (item["start_us"], item["end_us"]))
        for index, row in enumerate(source_rows):
            row["adjacent_shots"] = {
                "previous": source_rows[index - 1]["shot_id"] if index else None,
                "next": source_rows[index + 1]["shot_id"] if index + 1 < len(source_rows) else None,
            }
    return rows


def _purpose_entries(shots: list[dict]) -> list[dict]:
    entries = []
    for shot in shots:
        identity, purpose, visual = shot["product_identity"], shot["purpose"], shot["visual"]
        mismatch = list(shot["risk"]["reasons"])
        if identity["status"] in {"other", "ambiguous"}:
            mismatch.append(f"product_identity:{identity['status']}")
        if shot["text_overlays"]["wrong_brand"]:
            mismatch.append("wrong_brand_overlay")
        if visual["crop_9_16"]["review_required"]:
            mismatch.append("crop_review_required")
        qualified = (
            shot["evidence_basis"] == "visual_review"
            and shot["adoption"]["status"] in {"eligible", "eligible_with_risk"}
            and shot["boundary"]["accurate"]
            and shot["quality"]["total"] >= 50
        )
        entries.append({
            "shot_id": shot["shot_id"], "candidate_id": shot["candidate_id"],
            "source_id": shot["source_id"], "start_us": shot["start_us"], "end_us": shot["end_us"],
            "facets": {
                "primary_use": purpose["primary"], "secondary_uses": purpose["secondary"],
                "micro_use": purpose["micro_use"], "body_parts": visual["body_parts"],
                "actions": visual["actions"], "action_stage": visual["action_stage"],
                "identity_status": identity["status"], "brand_readable": identity["brand_readable"],
                "product_name_readable": identity["product_name_readable"],
                "shot_scale": visual["shot_scale"], "angle": visual["angle"],
                "subject_variant": visual["subject_variant"],
                "adoption": shot["adoption"]["status"], "risk_level": shot["risk"]["level"],
            },
            "match_reasons": shot["visible_evidence"], "mismatch_risks": sorted(set(mismatch)),
            "visually_qualified": qualified,
        })
    return entries


def _replacement_pools(entries: list[dict], shots: list[dict]) -> list[dict]:
    shot_map = {shot["shot_id"]: shot for shot in shots}
    grouped: dict[tuple, list[dict]] = {}
    for entry in entries:
        if not entry["visually_qualified"]:
            continue
        facets = entry["facets"]
        key = (
            facets["primary_use"], facets["micro_use"], tuple(facets["body_parts"]),
            tuple(facets["actions"]), facets["action_stage"], facets["identity_status"],
        )
        grouped.setdefault(key, []).append(entry)
    pools = []
    for key, members in sorted(grouped.items(), key=lambda item: repr(item[0])):
        serialized = json.dumps(key, ensure_ascii=False, separators=(",", ":"))
        source_order = list(dict.fromkeys(item["source_id"] for item in members))
        by_source = {
            source_id: [item for item in members if item["source_id"] == source_id]
            for source_id in source_order
        }
        members = [
            source_members[index]
            for index in range(max(map(len, by_source.values())))
            for source_members in by_source.values()
            if index < len(source_members)
        ]
        candidates = [{
            "shot_id": item["shot_id"], "candidate_id": item["candidate_id"],
            "source_id": item["source_id"], "start_us": item["start_us"], "end_us": item["end_us"],
            "subject_variant": shot_map[item["shot_id"]]["visual"]["subject_variant"],
            "shot_scale": item["facets"]["shot_scale"], "angle": item["facets"]["angle"],
            "composition": shot_map[item["shot_id"]]["visual"]["composition"],
        } for item in members]
        pools.append({
            "pool_id": "pool_" + hashlib.sha256(serialized.encode()).hexdigest()[:16],
            "semantic_key": {
                "primary_use": key[0], "micro_use": key[1], "body_parts": list(key[2]),
                "actions": list(key[3]), "action_stage": key[4], "identity_status": key[5],
            },
            "capacity": len(candidates),
            "unique_source_count": len({item["source_id"] for item in candidates}),
            "unique_candidate_count": len({item["candidate_id"] for item in candidates}),
            "candidates": candidates,
        })
    return pools


def _coverage(entries: list[dict]) -> list[dict]:
    dimensions: dict[str, list[dict]] = {}
    for entry in entries:
        facets = entry["facets"]
        names = {
            f"primary_use:{facets['primary_use']}", f"micro_use:{facets['micro_use']}",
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
    return [{
        "dimension": name,
        "tag_candidate_count": len(items),
        "visually_qualified_count": sum(item["visually_qualified"] for item in items),
        "unique_source_count": len({item["source_id"] for item in items if item["visually_qualified"]}),
        "unique_range_count": len({(item["source_id"], item["start_us"], item["end_us"]) for item in items if item["visually_qualified"]}),
        "unique_subject_variant_count": len({item["facets"]["subject_variant"] for item in items if item["visually_qualified"]}),
    } for name, items in sorted(dimensions.items())]


def _gaps(dimensions: list[dict]) -> list[dict]:
    counts = {item["dimension"]: item["visually_qualified_count"] for item in dimensions}
    required = {
        "micro_use:full_packshot": "完整商品包装",
        "readability:brand": "品牌可读",
        "readability:product_name": "品名可读",
        "micro_use:texture_closeup": "质地特写",
        "micro_use:initial_apply": "初始涂抹",
        "micro_use:spread": "推匀",
        "micro_use:massage": "按摩",
        "micro_use:absorption_surface": "吸收表面",
        "micro_use:product_link": "购物链接 CTA",
    }
    return [{
        "dimension": dimension, "label": label,
        "visually_qualified_count": counts.get(dimension, 0),
        "severity": "blocking" if counts.get(dimension, 0) == 0 else "low_capacity",
        "reuse_risk": "high" if counts.get(dimension, 0) < 3 else "low",
    } for dimension, label in required.items() if counts.get(dimension, 0) < 3]


def _read_object(path: Path, label: str) -> dict:
    try:
        payload = json.loads(_regular_file(path, label).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid {label}") from error
    if not isinstance(payload, dict):
        raise ValueError(f"invalid {label}")
    return payload


def _canonical_sha256(payload: dict) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _subgate_paths(job_dir: Path, gate_id: str) -> tuple[Path, Path, Path]:
    if gate_id not in {"gate_1a", "gate_1b"}:
        raise ValueError("invalid Skill 1 subgate")
    state = _job_file(job_dir, f"state/skill1_reviews/{gate_id}.json")
    decisions = _job_file(job_dir, f"state/skill1_reviews/{gate_id}.decisions.json")
    review = _job_file(job_dir, f"reviews/gate_01/{gate_id}.html")
    return state, decisions, review


def build_skill1_gate_reviews(job_dir: Path) -> dict[str, str]:
    """Build deterministic read-only Gate 1-A and 1-B review pages."""
    job_dir = Path(job_dir).resolve()
    assets = _read_object(_job_file(job_dir, "artifacts/01_research/asset_classification.json"), "asset classification")["assets"]
    shots = _read_object(_job_file(job_dir, "artifacts/01_research/shot_manifest.json"), "shot manifest")["shots"]
    pools = _read_object(_job_file(job_dir, "artifacts/01_research/replacement_pools.json"), "replacement pools")["pools"]
    gaps = _read_object(_job_file(job_dir, "artifacts/01_research/material_gap_report.json"), "material gap report")["gaps"]

    asset_cards = "".join(
        f'<article data-asset data-labels="{escape(" ".join(asset["categories"] + [asset["product_identity"]["status"]]), quote=True)}">'
        f'<h2>{escape(asset["source_id"])}</h2><p>{escape(asset["summary"])}</p>'
        f'<dl><dt>分类</dt><dd>{escape(", ".join(asset["categories"]))}</dd>'
        f'<dt>商品身份</dt><dd>{escape(asset["product_identity"]["status"])}</dd>'
        f'<dt>动作/部位</dt><dd>{escape(", ".join(asset["actions"] + asset["body_parts"]) or "—")}</dd>'
        f'<dt>继续切镜</dt><dd>{escape(str(asset["continue_to_shots"]))}</dd>'
        f'<dt>可见证据</dt><dd>{escape("；".join(asset["visible_evidence"]) or "—")}</dd></dl></article>'
        for asset in assets
    )
    gate_1a_html = f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>Gate 1-A</title>
<style>body{{font:14px/1.5 sans-serif;max-width:1180px;margin:auto;padding:24px}}nav,article{{border:1px solid #ddd;border-radius:8px;padding:14px;margin:10px 0}}button{{margin:4px}}dl{{display:grid;grid-template-columns:110px 1fr}}dt{{font-weight:700}}dd{{margin:0}}code{{background:#f4f4f4;padding:8px;display:block}}</style></head><body>
<h1>Gate 1-A｜整条素材分类审核</h1><nav><button data-filter="all">全部</button><button data-filter="target">目标商品</button><button data-filter="other">其他商品</button><button data-filter="none">无商品</button><button data-filter="manual_review">待人工判断</button></nav>
<p>逐条审核分类、商品身份和是否继续切镜。需要人工修正时，在决策文件的 <code>correction</code> 写入完整可见观察；不得修改源媒体。</p>{asset_cards}
<h2>人工修正与批准</h2><code>python3 -m tiktok_remix materials approve JOB_DIR --gate gate_1a --decisions DECISIONS.json --comment reviewed</code>
<script>document.querySelectorAll('[data-filter]').forEach(function(button){{button.addEventListener('click',function(){{var value=button.dataset.filter;document.querySelectorAll('[data-asset]').forEach(function(card){{card.hidden=value!=='all'&&!(card.dataset.labels||'').split(' ').includes(value)}})}})}})</script>
</body></html>'''

    shot_cards = []
    for shot in shots:
        previews = shot["previews"]
        preview_html = "".join(
            f'<img src="{escape(Path(value).relative_to("reviews/gate_01").as_posix(), quote=True)}" alt="{escape(name)}">'
            for name, value in previews.items() if name != "short_preview" and isinstance(value, str)
        )
        video = previews.get("short_preview")
        video_html = f'<video controls preload="none" src="{escape(Path(video).relative_to("reviews/gate_01").as_posix(), quote=True)}"></video>' if isinstance(video, str) else ""
        labels = " ".join([
            shot["product_identity"]["status"], shot["purpose"]["micro_use"],
            *shot["visual"]["body_parts"], *shot["risk"]["reasons"],
            *( ["brand_unreadable"] if not shot["product_identity"]["brand_readable"] else []),
            *( ["original_subtitles"] if shot["text_overlays"]["original_subtitles"] else []),
            *( ["high_risk"] if shot["risk"]["level"] == "high" else []),
        ])
        shot_cards.append(
            f'<article data-shot data-labels="{escape(labels, quote=True)}"><h2>{escape(shot["shot_id"])}</h2>'
            f'<p><strong>源上下文：</strong>{escape(shot["source_file"])} · {shot["start_us"]}–{shot["end_us"]} µs · '
            f'前镜头 {escape(str(shot["adjacent_shots"]["previous"]))} · 后镜头 {escape(str(shot["adjacent_shots"]["next"]))}</p>'
            f'<div class="previews">{preview_html}{video_html}</div><dl>'
            f'<dt>商品身份</dt><dd>{escape(shot["product_identity"]["status"])}</dd>'
            f'<dt>用途</dt><dd>{escape(shot["purpose"]["primary"] + " / " + shot["purpose"]["micro_use"])}</dd>'
            f'<dt>动作/部位</dt><dd>{escape(", ".join(shot["visual"]["actions"] + shot["visual"]["body_parts"]) or "—")}</dd>'
            f'<dt>景别/构图</dt><dd>{escape(shot["visual"]["shot_scale"] + " / " + shot["visual"]["composition"])}</dd>'
            f'<dt>风险</dt><dd>{escape(shot["risk"]["level"] + " · " + ", ".join(shot["risk"]["reasons"]))}</dd>'
            f'<dt>采用建议</dt><dd>{escape(shot["adoption"]["status"])}</dd></dl></article>'
        )
    pool_rows = "".join(f'<li>{escape(pool["pool_id"])} · 容量 {pool["capacity"]} · 来源 {pool["unique_source_count"]}</li>' for pool in pools) or "<li>无视觉合格替换池</li>"
    gap_rows = "".join(f'<li>{escape(gap["label"])} · {gap["severity"]} · 复用风险 {gap["reuse_risk"]}</li>' for gap in gaps) or "<li>无缺口</li>"
    gate_1b_html = f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>Gate 1-B</title>
<style>body{{font:14px/1.5 sans-serif;max-width:1280px;margin:auto;padding:24px}}nav,article,section{{border:1px solid #ddd;border-radius:8px;padding:14px;margin:10px 0}}button{{margin:4px}}.previews{{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}}img,video{{width:100%;height:180px;object-fit:contain;background:#111}}dl{{display:grid;grid-template-columns:110px 1fr}}dt{{font-weight:700}}dd{{margin:0}}code{{background:#f4f4f4;padding:8px;display:block}}</style></head><body>
<h1>Gate 1-B｜精确镜头与下游资格审核</h1><nav><button data-filter="all">全部</button><button data-filter="other">其他商品</button><button data-filter="ambiguous">身份不明</button><button data-filter="brand_unreadable">品牌不可读</button><button data-filter="original_subtitles">旧字幕</button><button data-filter="high_risk">高风险</button></nav>
<p>同屏核对源上下文、首/中/尾帧和短视频。人工修正写入完整 <code>correction</code>，Gate 1-B 批准前所有镜头均不可供下游使用。</p>{''.join(shot_cards)}
<section><h2>替换池</h2><ul>{pool_rows}</ul><h2>素材缺口</h2><ul>{gap_rows}</ul></section>
<h2>人工修正与批准</h2><code>python3 -m tiktok_remix materials approve JOB_DIR --gate gate_1b --decisions DECISIONS.json --comment reviewed</code>
<script>document.querySelectorAll('[data-filter]').forEach(function(button){{button.addEventListener('click',function(){{var value=button.dataset.filter;document.querySelectorAll('[data-shot]').forEach(function(card){{card.hidden=value!=='all'&&!(card.dataset.labels||'').split(' ').includes(value)}})}})}})</script>
</body></html>'''
    outputs = {}
    for gate_id, html in (("gate_1a", gate_1a_html), ("gate_1b", gate_1b_html)):
        _, _, path = _subgate_paths(job_dir, gate_id)
        atomic_write_text(path, html)
        outputs[gate_id] = path.relative_to(job_dir).as_posix()
    return outputs


def _replace_classified_library(job_dir: Path, asset_classification: dict, manifest: dict) -> None:
    artifact_root = _job_file(job_dir, "artifacts/01_research")
    current = artifact_root / "classified_library"
    temporary = artifact_root / f".classified_library.review.{time.time_ns()}"
    backup = artifact_root / f".classified_library.backup.{time.time_ns()}"
    source_paths = {
        source["source_id"]: _verified_manifest_file(source, "source")
        for source in manifest["sources"]
    }
    library = create_classified_library(temporary, asset_classification["assets"], source_paths)
    index = {
        **_artifact_base(
            asset_classification["job_id"], "classified_library_index",
            asset_classification["revision"], asset_classification["generated_at"], manifest["sources"],
        ),
        "version": "1.0", **library,
    }
    schema = json.loads((Path(__file__).resolve().parents[3] / "schemas/classified-library.schema.json").read_text(encoding="utf-8"))
    if not _schema_ok(index, schema):
        shutil.rmtree(temporary)
        raise ValueError("approved classified library schema validation failed")
    atomic_write_json(temporary / "index.json", index)
    try:
        os.replace(current, backup)
        os.replace(temporary, current)
    except Exception:
        if current.exists():
            shutil.rmtree(current)
        if backup.exists():
            os.replace(backup, current)
        if temporary.exists():
            shutil.rmtree(temporary)
        raise
    shutil.rmtree(backup)


def _subgate_approval(job_dir: Path, gate_id: str) -> dict:
    state_path, decisions_path, review_path = _subgate_paths(job_dir, gate_id)
    state = _read_object(state_path, f"{gate_id} approval")
    decisions = _read_object(decisions_path, f"{gate_id} decisions")
    if (
        state.get("decision") != "approved"
        or state.get("review_sha256") != _sha256(review_path)
        or state.get("decisions_sha256") != _canonical_sha256(decisions)
    ):
        raise ValueError(f"{gate_id} approval is stale")
    for ref in state.get("output_refs", []):
        path = _job_file(job_dir, ref.get("path"))
        if not path.is_file() or _sha256(path) != ref.get("sha256"):
            raise ValueError(f"{gate_id} approval is stale")
    return state


def approve_skill1_subgate(
    job_dir: Path,
    gate_id: str,
    decisions: dict,
    comment: str,
    decided_by_type: str = "human",
    decided_by_name: str = "operator",
) -> dict:
    """Record one hash-bound internal approval and apply reviewed corrections."""
    job_dir = Path(job_dir).resolve()
    job = _job(job_dir)
    decided_by = {"type": decided_by_type, "name": decided_by_name}
    from tiktok_remix.state import require_approval_actor
    require_approval_actor(job_dir, decided_by, comment)
    state_path, decisions_path, review_path = _subgate_paths(job_dir, gate_id)
    _regular_file(review_path, f"{gate_id} review")
    if not isinstance(decisions, dict) or not isinstance(comment, str):
        raise ValueError("invalid Skill 1 review decisions")
    state_path.parent.mkdir(parents=True, exist_ok=True)

    if gate_id == "gate_1a":
        artifact_path = _job_file(job_dir, "artifacts/01_research/asset_classification.json")
        artifact = _read_object(artifact_path, "asset classification")
        rows = decisions.get("assets")
        ids = [row.get("source_id") for row in rows] if isinstance(rows, list) and all(isinstance(row, dict) for row in rows) else []
        expected = [asset["source_id"] for asset in artifact["assets"]]
        if len(ids) != len(set(ids)) or set(ids) != set(expected):
            raise ValueError("asset decision coverage mismatch")
        by_id = {row["source_id"]: row for row in rows}
        for asset in artifact["assets"]:
            row = by_id[asset["source_id"]]
            if set(row) != {"source_id", "approved_for_shots", "reason", "correction"} or not isinstance(row["approved_for_shots"], bool) or not isinstance(row["reason"], str) or not row["reason"]:
                raise ValueError("invalid asset decision")
            correction = row["correction"]
            if correction is not None:
                source = {
                    "source_id": asset["source_id"], "source_relative_path": asset["source_file"],
                    "sha256": asset["source_sha256"], "size_bytes": asset["size_bytes"],
                    "source_mtime_ns": asset["source_mtime_ns"], "media_type": asset["media_type"],
                    "kind": asset["source_kind"],
                }
                asset.clear()
                asset.update(classify_asset(source, correction))
            asset["continue_to_shots"] = row["approved_for_shots"]
            asset["review_status"] = "approved" if row["approved_for_shots"] else "excluded"
        artifact["revision"] += 1
        artifact["generated_at"] = _now()
        schema = json.loads((Path(__file__).resolve().parents[3] / "schemas/asset-classification.schema.json").read_text(encoding="utf-8"))
        if not _schema_ok(artifact, schema):
            raise ValueError("approved asset classification schema validation failed")
        atomic_write_json(artifact_path, artifact)
        manifest = _read_object(_job_file(job_dir, "inputs/manifest.json"), "manifest")
        _replace_classified_library(job_dir, artifact, manifest)
        output_paths = [
            "artifacts/01_research/asset_classification.json",
            "artifacts/01_research/classified_library/index.json",
        ]
    else:
        try:
            _subgate_approval(job_dir, "gate_1a")
        except (OSError, ValueError) as error:
            message = "Gate 1-A approval is stale" if "stale" in str(error) else "Gate 1-A approval required"
            raise ValueError(message) from error
        shot_path = _job_file(job_dir, "artifacts/01_research/shot_manifest.json")
        shot_manifest = _read_object(shot_path, "shot manifest")
        rows = decisions.get("shots")
        ids = [row.get("shot_id") for row in rows] if isinstance(rows, list) and all(isinstance(row, dict) for row in rows) else []
        expected = [shot["shot_id"] for shot in shot_manifest["shots"]]
        if len(ids) != len(set(ids)) or set(ids) != set(expected):
            raise ValueError("shot decision coverage mismatch")
        asset_decisions = _read_object(_subgate_paths(job_dir, "gate_1a")[1], "gate_1a decisions")
        approved_sources = {row["source_id"] for row in asset_decisions["assets"] if row["approved_for_shots"]}
        by_id = {row["shot_id"]: row for row in rows}
        for shot in shot_manifest["shots"]:
            row = by_id[shot["shot_id"]]
            if set(row) != {"shot_id", "adopted", "reason", "correction"} or not isinstance(row["adopted"], bool) or not isinstance(row["reason"], str) or not row["reason"]:
                raise ValueError("invalid shot decision")
            if row["correction"] is not None:
                corrected = classify_shot(row["correction"])
                for name, value in corrected.items():
                    shot[name] = value
            if row["adopted"] and (shot["source_id"] not in approved_sources or shot["adoption"]["status"] == "ineligible"):
                raise ValueError("ineligible shot cannot be adopted")
            shot["review_status"] = "approved" if row["adopted"] else "rejected"
            shot["eligible_for_downstream"] = row["adopted"]
        eligible_ids = {shot["shot_id"] for shot in shot_manifest["shots"] if shot["eligible_for_downstream"]}
        entries = [entry for entry in _purpose_entries(shot_manifest["shots"]) if entry["shot_id"] in eligible_ids]
        generated_at = _now()
        revision = shot_manifest["revision"] + 1
        shot_manifest["revision"] = revision
        shot_manifest["generated_at"] = generated_at
        manifest_sources = _read_object(_job_file(job_dir, "inputs/manifest.json"), "manifest")["sources"]
        derived = {
            "purpose_match_index": ("purpose-match-index.schema.json", {**_artifact_base(job["job_id"], "purpose_match_index", revision, generated_at, manifest_sources), "version": "1.0", "entries": entries}),
            "replacement_pools": ("replacement-pools.schema.json", {**_artifact_base(job["job_id"], "replacement_pools", revision, generated_at, manifest_sources), "version": "1.0", "pools": _replacement_pools(entries, shot_manifest["shots"])}),
        }
        dimensions = _coverage(entries)
        derived["material_coverage"] = ("material-coverage.schema.json", {**_artifact_base(job["job_id"], "material_coverage", revision, generated_at, manifest_sources), "version": "1.0", "dimensions": dimensions})
        derived["material_gap_report"] = ("material-gap-report.schema.json", {**_artifact_base(job["job_id"], "material_gap_report", revision, generated_at, manifest_sources), "version": "1.0", "gaps": _gaps(dimensions)})
        schema_root = Path(__file__).resolve().parents[3] / "schemas"
        shot_schema = json.loads((schema_root / "shot-manifest.schema.json").read_text(encoding="utf-8"))
        if not _schema_ok(shot_manifest, shot_schema):
            raise ValueError("approved shot manifest schema validation failed")
        atomic_write_json(shot_path, shot_manifest)
        output_paths = ["artifacts/01_research/shot_manifest.json"]
        for artifact_id, (schema_name, payload) in derived.items():
            schema = json.loads((schema_root / schema_name).read_text(encoding="utf-8"))
            if not _schema_ok(payload, schema):
                raise ValueError(f"approved {artifact_id} schema validation failed")
            atomic_write_json(_job_file(job_dir, f"artifacts/01_research/{artifact_id}.json"), payload)
            output_paths.append(f"artifacts/01_research/{artifact_id}.json")
        selection = {
            **_artifact_base(job["job_id"], "selection", revision, generated_at, _read_object(_job_file(job_dir, "inputs/manifest.json"), "manifest")["sources"]),
            "version": "1.0", "gate_1a_approval_sha256": _sha256(_subgate_paths(job_dir, "gate_1a")[0]),
            "gate_1b_decisions_sha256": _canonical_sha256(decisions), "asset_decisions": asset_decisions["assets"],
            "shot_decisions": rows,
        }
        selection_schema = json.loads((schema_root / "selection-v3.schema.json").read_text(encoding="utf-8"))
        if not _schema_ok(selection, selection_schema):
            raise ValueError("selection schema validation failed")
        atomic_write_json(_job_file(job_dir, "artifacts/01_research/selection.json"), selection)
        output_paths.append("artifacts/01_research/selection.json")

    atomic_write_json(decisions_path, decisions)
    approval = {
        "schema_version": "1.0.0", "artifact_id": "skill1_subgate_approval",
        "job_id": job["job_id"], "revision": 1, "gate_id": gate_id,
        "decision": "approved", "decided_by": decided_by,
        "decided_at": _now(), "comment": comment,
        "review_path": review_path.relative_to(job_dir).as_posix(), "review_sha256": _sha256(review_path),
        "decisions_path": decisions_path.relative_to(job_dir).as_posix(), "decisions_sha256": _canonical_sha256(decisions),
        "output_refs": [{"path": path, "sha256": _sha256(_job_file(job_dir, path))} for path in output_paths],
    }
    approval_schema = json.loads((Path(__file__).resolve().parents[3] / "schemas/skill1-subgate-approval.schema.json").read_text(encoding="utf-8"))
    if not _schema_ok(approval, approval_schema):
        raise ValueError("Skill 1 subgate approval schema validation failed")
    atomic_write_json(state_path, approval)
    return approval


def _refresh_research_checkpoint(job_dir: Path, added: dict[str, str]) -> None:
    checkpoint_path = _job_file(job_dir, "state/checkpoints/01_research.json")
    if not checkpoint_path.is_file():
        return
    checkpoint = _read_object(checkpoint_path, "research checkpoint")
    report_path = _job_file(job_dir, checkpoint["validation"]["report_path"])
    report = _read_object(report_path, "research validation report")
    evidence = {item["path"]: item for item in report["outputs"]}
    outputs = {item["path"]: item for item in checkpoint["outputs"]}
    for path, schema_path in added.items():
        payload = _read_object(_job_file(job_dir, path), path)
        outputs[path] = {
            "artifact_id": payload["artifact_id"], "revision": payload["revision"],
            "path": path, "sha256": _sha256(_job_file(job_dir, path)),
        }
        evidence[path] = {
            "path": path, "sha256": outputs[path]["sha256"], "schema_path": schema_path,
            "schema_sha256": _sha256(_job_file(job_dir, schema_path)), "media": "not_applicable",
        }
    for path, output in outputs.items():
        file_path = _job_file(job_dir, path)
        output["sha256"] = _sha256(file_path)
        item = evidence[path]
        item["sha256"] = output["sha256"]
        if file_path.suffix.lower() == ".json":
            item["schema_sha256"] = _sha256(_job_file(job_dir, item["schema_path"]))
    report["outputs"] = [evidence[path] for path in sorted(evidence)]
    atomic_write_json(report_path, report)
    checkpoint["revision"] += 1
    checkpoint["finished_at"] = _now()
    checkpoint["outputs"] = [outputs[path] for path in sorted(outputs)]
    checkpoint["validation"] = {
        "status": "passed", "report_path": checkpoint["validation"]["report_path"],
        "report_sha256": _sha256(report_path),
    }
    from tiktok_remix.state import write_checkpoint
    write_checkpoint(job_dir, checkpoint)


def package_skill1_handoff(job_dir: Path) -> dict:
    """Seal the reviewed Skill 1 artifacts; the handoff file is written last."""
    job_dir = Path(job_dir).resolve()
    job = _job(job_dir)
    try:
        _subgate_approval(job_dir, "gate_1a")
        _subgate_approval(job_dir, "gate_1b")
    except (OSError, ValueError) as error:
        raise ValueError("current Gate 1-A and Gate 1-B approvals required") from error
    inputs = _research_inputs(job_dir, job)
    if "skill1-input.json" not in inputs:
        raise ValueError("Skill 1 contract input required for formal handoff")
    manifest = inputs["manifest.json"]
    generated_at = _now()
    selection = _read_object(_job_file(job_dir, "artifacts/01_research/selection.json"), "selection")
    revision = selection["revision"]
    base = _artifact_base(job["job_id"], "unused", revision, generated_at, manifest["sources"])
    common = {key: value for key, value in base.items() if key != "artifact_id"}
    contract = inputs["skill1-input.json"]
    intake = inputs["product_intake.json"]
    product_facts_ref = {
        **common, "artifact_id": "product_facts_ref", "version": "1.0",
        "product_intake_ref": contract["product_intake"],
        "product_facts_ref": intake["product_facts_ref"],
        "claim_policy_ref": intake["claim_policy_ref"],
    }
    source_manifest = {
        **common, "artifact_id": "source_manifest", "version": "1.0",
        "production_manifest_ref": contract["production_manifest"],
        "sources": [{
            "source_id": source["source_id"], "source_file": source["source_relative_path"],
            "sha256": source["sha256"], "size_bytes": source["size_bytes"],
            "media_type": source["media_type"],
        } for source in manifest["sources"]],
    }
    integrity_rows = []
    for source in manifest["sources"]:
        path = _verified_manifest_file(source, "source")
        observed = _sha256(path)
        if observed != source["sha256"] or path.stat().st_size != source["size_bytes"]:
            raise ValueError("source integrity mismatch while packaging")
        integrity_rows.append({
            "source_id": source["source_id"], "expected_sha256": source["sha256"],
            "observed_sha256": observed, "size_bytes": path.stat().st_size, "status": "passed",
        })
    source_integrity = {
        **common, "artifact_id": "source_integrity", "version": "1.0",
        "status": "passed", "sources": integrity_rows,
    }
    schema_root = Path(__file__).resolve().parents[3] / "schemas"
    schema_names = {
        "product_facts_ref": "product-facts-ref.schema.json",
        "source_manifest": "source-manifest-v3.schema.json",
        "asset_classification": "asset-classification.schema.json",
        "shot_manifest": "shot-manifest.schema.json",
        "selection": "selection-v3.schema.json",
        "materials": "materials-v2.schema.json",
        "purpose_match_index": "purpose-match-index.schema.json",
        "replacement_pools": "replacement-pools.schema.json",
        "material_coverage": "material-coverage.schema.json",
        "material_gap_report": "material-gap-report.schema.json",
        "source_integrity": "source-integrity.schema.json",
    }
    new_payloads = {
        "product_facts_ref": product_facts_ref,
        "source_manifest": source_manifest,
        "source_integrity": source_integrity,
    }
    for artifact_id, payload in new_payloads.items():
        schema = json.loads((schema_root / schema_names[artifact_id]).read_text(encoding="utf-8"))
        if not _schema_ok(payload, schema):
            raise ValueError(f"formal {artifact_id} schema validation failed")
    artifact_root = _job_file(job_dir, "artifacts/01_research")
    evidence_root = artifact_root / "evidence"
    evidence_root.mkdir(exist_ok=True)
    paths = {
        "product_facts_ref": artifact_root / "product_facts_ref.json",
        "source_manifest": artifact_root / "source_manifest.json",
        "source_integrity": evidence_root / "source_integrity.json",
    }
    for artifact_id, payload in new_payloads.items():
        atomic_write_json(paths[artifact_id], payload)
    schema_stage = artifact_root / "schemas"
    schema_stage.mkdir(exist_ok=True)
    rows = []
    for artifact_id, schema_name in schema_names.items():
        path = paths.get(artifact_id, artifact_root / f"{artifact_id}.json")
        payload = _read_object(path, artifact_id.replace("_", " "))
        schema = json.loads((schema_root / schema_name).read_text(encoding="utf-8"))
        if payload.get("artifact_id") != artifact_id or payload.get("job_id") != job["job_id"] or not _schema_ok(payload, schema):
            raise ValueError(f"formal {artifact_id} validation failed")
        snapshot = schema_stage / schema_name
        atomic_write_json(snapshot, schema)
        rows.append({
            "artifact_id": artifact_id, "revision": payload["revision"],
            "path": path.relative_to(job_dir).as_posix(), "sha256": _sha256(path),
            "schema_path": snapshot.relative_to(job_dir).as_posix(), "schema_sha256": _sha256(snapshot),
        })
    handoff = {
        "schema_version": "1.0.0", "artifact_id": "skill1_handoff",
        "job_id": job["job_id"], "revision": revision, "generated_at": generated_at,
        "product_intake_ref": contract["product_intake"], "artifacts": rows,
        "extensions": {
            "gate_1a_approval_sha256": _sha256(_subgate_paths(job_dir, "gate_1a")[0]),
            "gate_1b_approval_sha256": _sha256(_subgate_paths(job_dir, "gate_1b")[0]),
        },
    }
    handoff_schema = json.loads((schema_root / "skill1-handoff.schema.json").read_text(encoding="utf-8"))
    if not _schema_ok(handoff, handoff_schema):
        raise ValueError("formal Skill 1 handoff schema validation failed")
    atomic_write_json(schema_stage / "skill1-handoff.schema.json", handoff_schema)
    handoff_path = artifact_root / "skill1_handoff.json"
    atomic_write_json(handoff_path, handoff)
    from tiktok_remix.framework import validate_skill1_handoff
    validate_skill1_handoff(job_dir, job)
    added = {
        row["path"]: row["schema_path"] for row in rows
    }
    added["artifacts/01_research/skill1_handoff.json"] = "artifacts/01_research/schemas/skill1-handoff.schema.json"
    _refresh_research_checkpoint(job_dir, added)
    from tiktok_remix.review import build_review
    build_review(job_dir, "gate_01")
    return handoff


def _validated_material_decisions(extensions: dict, decision_keys: set) -> dict:
    decisions = extensions.get("material_decisions", {})
    if not isinstance(decisions, dict):
        raise ValueError("material_decisions must be an object")
    unknown_keys = set(decisions) - decision_keys
    if unknown_keys:
        raise ValueError(f"unknown material decision key: {sorted(unknown_keys)[0]}")
    allowed = {
        "product_mismatch", "quality_score", "primary_use", "tags",
        "visible_reasons", "priority",
    }
    for decision_key, decision in decisions.items():
        if not isinstance(decision, dict):
            raise ValueError(f"invalid material decision: {decision_key}")
        unknown_fields = set(decision) - allowed
        if unknown_fields:
            raise ValueError(f"unknown material decision field: {sorted(unknown_fields)[0]}")
        mismatch = decision.get("product_mismatch")
        if mismatch is not None and not isinstance(mismatch, bool):
            raise ValueError("product_mismatch must be a boolean")
        quality = decision.get("quality_score")
        if quality is not None and (
            not isinstance(quality, int) or isinstance(quality, bool) or not 0 <= quality <= 100
        ):
            raise ValueError("invalid quality score")
        if decision.get("primary_use") not in CATEGORIES | {None}:
            raise ValueError("invalid primary use")
        for name in ("tags", "visible_reasons"):
            value = decision.get(name, [])
            if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                raise ValueError(f"invalid {name}")
        if decision.get("priority", "normal") not in {"low", "normal", "high"}:
            raise ValueError("invalid priority")
    return decisions


def _validated_product_facts(brief: dict, production_source_ids: set) -> tuple[list, list]:
    facts = brief.get("facts")
    claims = brief.get("claim_authorizations")
    if not isinstance(facts, list) or not facts:
        raise ValueError("facts must be a non-empty list")
    if not isinstance(claims, list) or not claims:
        raise ValueError("claim_authorizations must be a non-empty list")

    fact_fields = {"fact_id", "statement", "source_ids", "status"}
    fact_ids = set()
    for fact in facts:
        if not isinstance(fact, dict) or set(fact) != fact_fields:
            raise ValueError("invalid fact")
        fact_id = fact.get("fact_id")
        if not isinstance(fact_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", fact_id):
            raise ValueError("invalid fact_id")
        if fact_id in fact_ids:
            raise ValueError("duplicate fact_id")
        fact_ids.add(fact_id)
        if not isinstance(fact.get("statement"), str) or not fact["statement"].strip():
            raise ValueError("invalid fact statement")
        source_ids = fact.get("source_ids")
        if (
            not isinstance(source_ids, list)
            or not source_ids
            or any(not isinstance(source_id, str) or source_id not in production_source_ids for source_id in source_ids)
        ):
            raise ValueError("unknown fact source_id")
        if fact.get("status") not in {"verified", "unverified", "rejected"}:
            raise ValueError("invalid fact status")

    claim_fields = {"claim_id", "claim", "authorized", "source_fact_ids", "risk_labels"}
    claim_ids = set()
    for claim in claims:
        if not isinstance(claim, dict) or set(claim) != claim_fields:
            raise ValueError("invalid claim_authorization")
        claim_id = claim.get("claim_id")
        if not isinstance(claim_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", claim_id):
            raise ValueError("invalid claim_id")
        if claim_id in claim_ids:
            raise ValueError("duplicate claim_id")
        claim_ids.add(claim_id)
        if not isinstance(claim.get("claim"), str) or not claim["claim"].strip():
            raise ValueError("invalid claim")
        if not isinstance(claim.get("authorized"), bool):
            raise ValueError("invalid claim authorization")
        source_fact_ids = claim.get("source_fact_ids")
        if not isinstance(source_fact_ids, list) or any(
            not isinstance(fact_id, str) or fact_id not in fact_ids
            for fact_id in source_fact_ids
        ):
            raise ValueError("unknown claim source_fact_id")
        risk_labels = claim.get("risk_labels")
        if not isinstance(risk_labels, list) or any(
            not isinstance(label, str) or not label for label in risk_labels
        ):
            raise ValueError("invalid claim risk_labels")
    return facts, claims


def _research_product_facts(inputs: dict, production_source_ids: set) -> tuple[list, list]:
    if "product_facts.json" not in inputs:
        return _validated_product_facts(inputs["brief.json"], production_source_ids)
    status_map = {"approved": "verified", "restricted": "unverified", "rejected": "rejected"}
    facts = [{
        "fact_id": item["fact_id"],
        "statement": item["statement"],
        "source_ids": item["evidence_image_ids"],
        "status": status_map[item["status"]],
    } for item in inputs["product_facts.json"]["facts"]]
    claims = [{
        "claim_id": item["claim_id"],
        "claim": item["claim"],
        "authorized": item["status"] == "allowed",
        "source_fact_ids": item["source_fact_ids"],
        "risk_labels": item["risk_labels"],
    } for item in inputs["claim_policy.json"]["claims"]]
    return facts, claims


def _artifact_base(job_id: str, artifact_id: str, revision: int, generated_at: str, sources: list) -> dict:
    return {
        "schema_version": "1.0.0",
        "artifact_id": artifact_id,
        "job_id": job_id,
        "revision": revision,
        "generated_at": generated_at,
        "produced_by": {
            "stage": "01_research",
            "module": "tiktok-material-standardizer",
            "version": "2.0.0",
        },
        "input_refs": [
            {"ref_type": "source", "ref_id": item["source_id"]}
            for item in sources
        ],
        "extensions": {},
    }


def run_research_stage(
    job_dir: Path, probe=None, render=None, preview=None, *, workers: int = 4
) -> dict:
    """Create V2 research artifacts from verified production inputs only."""
    if not isinstance(workers, int) or isinstance(workers, bool) or not 1 <= workers <= 8:
        raise ValueError("workers must be in 1..8")
    # ponytail: keep publication deterministic; add a bounded render pool only after profiling proves it is needed.
    job_dir = Path(job_dir)
    if job_format(job_dir) != "v2":
        raise ValueError("research stage requires a V2 job")
    _recover_or_isolate_staging(
        job_dir, _job_file(job_dir, "state/staging/01_research")
    )
    job = _job(job_dir)
    inputs = _research_inputs(job_dir, job)
    manifest = inputs["manifest.json"]
    references = inputs["references.json"]
    fact_rows, claim_rows = _research_product_facts(
        inputs, {item["source_id"] for item in manifest["sources"]}
    )
    verified = [(item, _verified_manifest_file(item, "source")) for item in manifest["sources"]]
    for relative in (
        "artifacts/01_research",
        "artifacts/01_research/preflight.json",
        "artifacts/01_research/product_facts.json",
        "artifacts/01_research/materials.json",
        "artifacts/01_research/schemas",
        "reviews/gate_01",
        "reviews/gate_01/materials",
        "reviews/gate_01/01_research.validation.json",
        "assets/materials",
        "state/staging",
    ):
        checked = _job_file(job_dir, relative)
        if checked.exists() and relative.endswith(".json"):
            _regular_file(checked, relative)
    extensions = manifest.get("extensions")
    extensions = extensions if isinstance(extensions, dict) else {}
    observations = extensions.get("asset_observations", {})
    if not isinstance(observations, dict):
        raise ValueError("asset_observations must be an object")
    source_ids = {source["source_id"] for source, _ in verified}
    unknown_observations = set(observations) - source_ids
    if unknown_observations:
        raise ValueError(f"unknown asset observation: {sorted(unknown_observations)[0]}")
    shot_boundaries = _validated_shot_boundaries(extensions, source_ids)
    asset_rows = [
        classify_asset(
            {**source, "source_mtime_ns": path.stat().st_mtime_ns},
            observations.get(source["source_id"]),
        )
        for source, path in verified
    ]
    staging_parent = _job_file(job_dir, "state/staging")
    staging_parent.mkdir(exist_ok=True)
    staging = _job_file(job_dir, "state/staging/01_research")
    staging.mkdir()
    artifact_stage = staging / "artifacts"
    review_stage = staging / "reviews"
    asset_stage = staging / "assets"
    source_stage = staging / "sources"
    for directory in (artifact_stage / "schemas", review_stage / "materials", asset_stage, source_stage):
        directory.mkdir(parents=True)
    transaction = None
    try:
        snapshots = []
        for source, path in verified:
            snapshot = source_stage / f"{source['source_id']}.bin"
            shutil.copyfile(path, snapshot)
            _regular_file(snapshot, "source snapshot")
            if snapshot.stat().st_size != source["size_bytes"] or _sha256(snapshot) != source["sha256"]:
                raise ValueError("source snapshot integrity mismatch")
            snapshot.chmod(0o400)
            _verified_manifest_file(source, "source")
            snapshots.append((source, snapshot))

        candidates, rejected = [], []
        plans = []
        asset_by_source = {asset["source_id"]: asset for asset in asset_rows}
        for source, path in snapshots:
            _verified_manifest_file(source, "source")
            media_type = str(source.get("media_type", ""))
            kind = source.get("kind")
            if not media_type.startswith(("video/", "image/")):
                rejected.append({"source_id": source["source_id"], "issues": ["unsupported production media"]})
                continue
            if observations and not asset_by_source[source["source_id"]]["continue_to_shots"]:
                rejected.append({"source_id": source["source_id"], "issues": ["whole asset not cleared for shot processing"]})
                continue
            is_image = media_type.startswith("image/")
            if kind not in {"video", "image"} or (kind == "image") != is_image:
                raise ValueError("source kind and media_type mismatch")
            try:
                metadata = probe(path) if probe is not None else probe_media(path, is_image=is_image)
                ranges = (
                    [(0, 1_000_000)]
                    if is_image
                    else _shot_ranges(
                        metadata["duration"],
                        shot_boundaries.get(source["source_id"], []),
                        [],
                    )
                )
            except (OSError, RuntimeError, TypeError, ValueError, KeyError, json.JSONDecodeError) as error:
                rejected.append({"source_id": source["source_id"], "issues": [f"probe failed: {error}"]})
                continue
            _verified_manifest_file(source, "source")
            if path.stat().st_size != source["size_bytes"] or _sha256(path) != source["sha256"]:
                raise ValueError("source snapshot integrity mismatch")
            for start_us, end_us in ranges:
                decision_key = f"{source['source_id']}:{start_us}:{end_us}"
                plans.append((source, path, metadata, is_image, decision_key, start_us, end_us))

        decisions = _validated_material_decisions(
            extensions, {plan[4] for plan in plans}
        )
        preview_paths = {}
        preview_renderer = preview or (render_shot_preview_bundle if render is None else None)
        for source, path, metadata, is_image, decision_key, start_us, end_us in plans:
            decision = decisions.get(decision_key, {})
            candidate_id = "candidate_" + hashlib.sha256(decision_key.encode()).hexdigest()[:16]
            final_sheet = f"reviews/gate_01/materials/{candidate_id}.jpg"
            try:
                _verified_manifest_file(source, "source")
                renderer = render or (
                    render_still_contact_sheet if is_image else render_contact_sheet
                )
                candidate = _research_candidate(
                    source, path, metadata, decision_key, start_us, end_us,
                    renderer, decision,
                    review_stage / "materials" / f"{candidate_id}.jpg", final_sheet,
                )
            except InvalidContactSheetError:
                raise
            except (OSError, RuntimeError, TypeError, ValueError, KeyError) as error:
                rejected.append({"source_id": source["source_id"], "issues": [f"contact sheet failed: {error}"]})
                continue
            _verified_manifest_file(source, "source")
            if path.stat().st_size != source["size_bytes"] or _sha256(path) != source["sha256"]:
                raise ValueError("source snapshot integrity mismatch")
            candidates.append(candidate)
            if preview_renderer is not None:
                shot_id = "shot_" + hashlib.sha256(decision_key.encode()).hexdigest()[:16]
                relative_root = f"reviews/gate_01/shots/{shot_id}"
                preview_renderer(
                    path, review_stage / "shots" / shot_id,
                    start_us / 1_000_000, end_us / 1_000_000, is_image,
                )
                preview_paths[decision_key] = {
                    "first_frame": f"{relative_root}/first.jpg",
                    "middle_frame": f"{relative_root}/middle.jpg",
                    "last_frame": f"{relative_root}/last.jpg",
                    "short_preview": f"{relative_root}/preview.mp4",
                }

        for source, _ in verified:
            _verified_manifest_file(source, "source")
        generated_at = _now()
        current_materials = _job_file(job_dir, "artifacts/01_research/materials.json")
        if current_materials.exists():
            current = json.loads(
                _regular_file(current_materials, "materials.json").read_text(
                    encoding="utf-8"
                )
            )
            revision = int(current.get("revision", 0)) + 1
        else:
            revision = 1
        preflight = {
            **_artifact_base(job["job_id"], "preflight", revision, generated_at, manifest["sources"]),
            "version": "1.0",
            "production_source_count": len(verified),
            "isolated_reference_count": len(references["references"]),
            "source_integrity": "passed",
        }
        product_facts = {
            **_artifact_base(job["job_id"], "product_facts", revision, generated_at, manifest["sources"]),
            "version": "1.0", "facts": fact_rows, "claim_authorizations": claim_rows,
        }
        materials = {
            **_artifact_base(job["job_id"], "materials", revision, generated_at, manifest["sources"]),
            "version": "2.0", "clips": [], "candidates": candidates, "rejected": rejected,
        }
        asset_classification = {
            **_artifact_base(job["job_id"], "asset_classification", revision, generated_at, manifest["sources"]),
            "version": "3.0", "assets": asset_rows,
        }
        library_data = create_classified_library(
            artifact_stage / "classified_library",
            asset_rows,
            {source["source_id"]: path for source, path in verified},
        )
        classified_library_index = {
            **_artifact_base(job["job_id"], "classified_library_index", revision, generated_at, manifest["sources"]),
            "version": "1.0", **library_data,
        }
        shots = _shot_rows(candidates, extensions.get("shot_observations", {}), preview_paths)
        purpose_entries = _purpose_entries(shots)
        coverage_dimensions = _coverage(purpose_entries)
        shot_manifest = {
            **_artifact_base(job["job_id"], "shot_manifest", revision, generated_at, manifest["sources"]),
            "version": "1.0", "shots": shots,
        }
        purpose_match_index = {
            **_artifact_base(job["job_id"], "purpose_match_index", revision, generated_at, manifest["sources"]),
            "version": "1.0", "entries": purpose_entries,
        }
        replacement_pools = {
            **_artifact_base(job["job_id"], "replacement_pools", revision, generated_at, manifest["sources"]),
            "version": "1.0", "pools": _replacement_pools(purpose_entries, shots),
        }
        material_coverage = {
            **_artifact_base(job["job_id"], "material_coverage", revision, generated_at, manifest["sources"]),
            "version": "1.0", "dimensions": coverage_dimensions,
        }
        material_gap_report = {
            **_artifact_base(job["job_id"], "material_gap_report", revision, generated_at, manifest["sources"]),
            "version": "1.0", "gaps": _gaps(coverage_dimensions),
        }
        payloads = (
            ("preflight", preflight, "preflight.schema.json"),
            ("product_facts", product_facts, "product-facts.schema.json"),
            ("materials", materials, "materials-v2.schema.json"),
            ("asset_classification", asset_classification, "asset-classification.schema.json"),
            ("shot_manifest", shot_manifest, "shot-manifest.schema.json"),
            ("purpose_match_index", purpose_match_index, "purpose-match-index.schema.json"),
            ("replacement_pools", replacement_pools, "replacement-pools.schema.json"),
            ("material_coverage", material_coverage, "material-coverage.schema.json"),
            ("material_gap_report", material_gap_report, "material-gap-report.schema.json"),
        )
        outputs, evidence_outputs = [], []
        schema_root = Path(__file__).resolve().parents[3] / "schemas"
        for artifact_id, payload, schema_name in payloads:
            schema = json.loads((schema_root / schema_name).read_text(encoding="utf-8"))
            if not _schema_ok(payload, schema):
                raise ValueError(f"schema validation failed: {schema_name}")
            schema_stage = artifact_stage / "schemas" / schema_name
            atomic_write_json(schema_stage, schema)
            output = artifact_stage / f"{artifact_id}.json"
            atomic_write_json(output, payload)
            relative = f"artifacts/01_research/{artifact_id}.json"
            digest = _sha256(output)
            outputs.append({"artifact_id": artifact_id, "revision": revision, "path": relative, "sha256": digest})
            evidence_outputs.append({
                "path": relative, "sha256": digest,
                "schema_path": f"artifacts/01_research/schemas/{schema_name}",
                "schema_sha256": _sha256(schema_stage), "media": "not_applicable",
            })
        library_schema_name = "classified-library.schema.json"
        library_schema = json.loads((schema_root / library_schema_name).read_text(encoding="utf-8"))
        if not _schema_ok(classified_library_index, library_schema):
            raise ValueError(f"schema validation failed: {library_schema_name}")
        library_schema_stage = artifact_stage / "schemas" / library_schema_name
        atomic_write_json(library_schema_stage, library_schema)
        library_index_stage = artifact_stage / "classified_library" / "index.json"
        atomic_write_json(library_index_stage, classified_library_index)
        library_relative = "artifacts/01_research/classified_library/index.json"
        library_digest = _sha256(library_index_stage)
        outputs.append({"artifact_id": "classified_library_index", "revision": revision, "path": library_relative, "sha256": library_digest})
        evidence_outputs.append({
            "path": library_relative, "sha256": library_digest,
            "schema_path": f"artifacts/01_research/schemas/{library_schema_name}",
            "schema_sha256": _sha256(library_schema_stage), "media": "not_applicable",
        })
        for candidate in candidates:
            staged = staging / candidate["contact_sheet"].replace("reviews/gate_01/", "reviews/")
            validate_video_file(staged)
            _regular_file(staged, "contact sheet")
            digest = _sha256(staged)
            outputs.append({"artifact_id": candidate["candidate_id"], "revision": revision, "path": candidate["contact_sheet"], "sha256": digest})
            evidence_outputs.append({"path": candidate["contact_sheet"], "sha256": digest, "media": "passed"})
        for paths in preview_paths.values():
            for relative in paths.values():
                staged = staging / relative.replace("reviews/gate_01/", "reviews/")
                _regular_file(staged, "shot preview")
                digest = _sha256(staged)
                outputs.append({"artifact_id": Path(relative).stem, "revision": revision, "path": relative, "sha256": digest})
                evidence_outputs.append({"path": relative, "sha256": digest, "media": "passed"})
        report = {"stage_id": "01_research", "outputs": evidence_outputs}
        report_stage = review_stage / "01_research.validation.json"
        atomic_write_json(report_stage, report)
        result = {
            "status": "completed", "outputs": outputs,
            "validation": {"status": "passed", "report_path": "reviews/gate_01/01_research.validation.json", "report_sha256": _sha256(report_stage)},
            "preflight": preflight, "product_facts": product_facts,
            "materials": materials, "asset_classification": asset_classification,
            "classified_library_index": classified_library_index,
            "shot_manifest": shot_manifest, "purpose_match_index": purpose_match_index,
            "replacement_pools": replacement_pools, "material_coverage": material_coverage,
            "material_gap_report": material_gap_report,
        }
        for source, _ in verified:
            _verified_manifest_file(source, "source")
        transaction = _publish_research_group(job_dir, staging)
        result["transaction"] = transaction
        return result
    finally:
        if staging.exists() and transaction is None and not _transaction_record(staging).exists():
            shutil.rmtree(staging)


def suggest_category(source_file: str):
    return next(
        (
            category
            for keyword, category in CATEGORY_KEYWORDS
            if keyword in source_file
        ),
        None,
    )


def parse_scene_times(stderr: str) -> list:
    return sorted(
        {
            float(value)
            for value in re.findall(r"pts_time:([0-9]+(?:\.[0-9]+)?)", stderr)
        }
    )


def normalize_segments(
    duration: float,
    cuts: list,
    minimum: float = 1.0,
    maximum: float = 6.0,
) -> list:
    duration = float(duration)
    if duration < minimum:
        return []
    boundaries = [
        0.0,
        *sorted({float(cut) for cut in cuts if 0 < float(cut) < duration}),
        duration,
    ]
    spans = []
    start = boundaries[0]
    for end in boundaries[1:]:
        if end - start >= minimum:
            spans.append([start, end])
            start = end
    if start < duration:
        if spans:
            spans[-1][1] = duration
        else:
            spans.append([0.0, duration])

    segments = []
    for start, end in spans:
        count = max(1, math.ceil((end - start) / maximum))
        size = (end - start) / count
        for index in range(count):
            segment_start = start + index * size
            segment_end = end if index == count - 1 else start + (index + 1) * size
            segments.append(
                {
                    "start": round(segment_start, 3),
                    "end": round(segment_end, 3),
                }
            )
    return segments


def detect_scene_times(path: Path, threshold: float = 0.28) -> list:
    result = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-i",
            str(path),
            "-vf",
            f"select=gt(scene\\,{threshold}),showinfo",
            "-an",
            "-f",
            "null",
            "-",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "scene detection failed")
    return parse_scene_times(result.stderr)


def render_contact_sheet(
    source: Path,
    output: Path,
    start: float,
    end: float,
) -> None:
    duration = end - start
    times = [start + duration * fraction for fraction in (0.15, 0.5, 0.85)]
    output.parent.mkdir(parents=True, exist_ok=True)
    command = ["ffmpeg", "-v", "error", "-y"]
    for timestamp in times:
        command.extend(["-ss", _seconds(timestamp), "-i", str(source)])
    command.extend(
        [
            "-filter_complex",
            (
                "[0:v]scale=360:-2[a];[1:v]scale=360:-2[b];"
                "[2:v]scale=360:-2[c];[a][b][c]hstack=inputs=3[out]"
            ),
            "-map",
            "[out]",
            "-frames:v",
            "1",
            str(output),
        ]
    )
    _run_ffmpeg(command)
    if not output.is_file():
        raise RuntimeError("ffmpeg produced no contact sheet")


def render_still_contact_sheet(
    source: Path,
    output: Path,
    _start: float = 0.0,
    _end: float = 1.0,
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(source),
            "-filter_complex",
            "[0:v]scale=360:-2,split=3[a][b][c];[a][b][c]hstack=inputs=3[out]",
            "-map",
            "[out]",
            "-frames:v",
            "1",
            str(output),
        ]
    )
    if not output.is_file():
        raise RuntimeError("ffmpeg produced no contact sheet")


def prepare_materials(
    job_dir: Path,
    threshold: float = 0.28,
    detect=None,
    render=None,
) -> dict:
    detect = detect or detect_scene_times
    render = render or render_contact_sheet
    materials_dir = job_dir / "materials"
    scan = json.loads((materials_dir / "scan.json").read_text())
    source_dir = Path(scan["source_dir"])
    source_root = source_dir.resolve()
    analysis_dir = materials_dir / "analysis"
    candidates = []
    rejected = []

    for source in scan["files"]:
        source_file = source["source_file"]
        if source.get("duplicate_of") or source.get("issues"):
            rejected.append(
                {
                    "source_file": source_file,
                    "issues": (
                        ["duplicate source"] if source.get("duplicate_of") else []
                    )
                    + list(source.get("issues", [])),
                }
            )
            continue
        source_path = (source_dir / source_file).resolve()
        try:
            source_path.relative_to(source_root)
        except ValueError:
            rejected.append(
                {
                    "source_file": source_file,
                    "issues": ["source path outside source directory"],
                }
            )
            continue
        if not source_path.is_file():
            rejected.append(
                {"source_file": source_file, "issues": ["source file not found"]}
            )
            continue
        try:
            cuts = detect(source_path, threshold)
            segments = normalize_segments(source["duration"], cuts)
        except (OSError, RuntimeError, TypeError, ValueError) as error:
            rejected.append(
                {
                    "source_file": source_file,
                    "issues": [f"scene detection failed: {error}"],
                }
            )
            continue
        if not segments:
            rejected.append(
                {
                    "source_file": source_file,
                    "issues": ["source shorter than 1 second"],
                }
            )
            continue

        for segment in segments:
            candidate_id = f"candidate_{len(candidates) + 1:03d}"
            contact_sheet = analysis_dir / f"{candidate_id}.jpg"
            try:
                render(
                    source_path,
                    contact_sheet,
                    segment["start"],
                    segment["end"],
                )
                if not contact_sheet.is_file():
                    raise RuntimeError("contact sheet not created")
            except (OSError, RuntimeError) as error:
                rejected.append(
                    {
                        "source_file": source_file,
                        "segment": segment,
                        "issues": [f"contact sheet failed: {error}"],
                    }
                )
                continue
            landscape = source["width"] > source["height"]
            candidates.append(
                {
                    "candidate_id": candidate_id,
                    "source_file": source_file,
                    **segment,
                    "contact_sheet": contact_sheet.relative_to(job_dir).as_posix(),
                    "suggested_category": suggest_category(source_file),
                    "category_confidence": None,
                    "category": None,
                    "tags": [],
                    "quality_score": None,
                    "quality_issues": [],
                    "quality_approved": False,
                    "crop": {
                        "mode": "subject" if landscape else "center",
                        "focal_x": None,
                        "confidence": None,
                        "review_required": landscape,
                        "approved": False,
                    },
                    "licensed": None,
                }
            )

    result = {
        "version": "2.0",
        "scene_threshold": threshold,
        "candidates": candidates,
        "rejected": rejected,
    }
    _write_json(materials_dir / "selection.json", result)
    write_material_report(job_dir)
    return result


def candidate_issues(scan: dict, candidate: dict) -> list:
    issues = []
    if scan.get("duplicate_of"):
        issues.append("duplicate source")
    issues.extend(f"source issue: {issue}" for issue in scan.get("issues", []))
    if candidate.get("licensed") is not True:
        issues.append("license not confirmed")
    category = candidate.get("category")
    if category is None:
        issues.append("category not confirmed")
    elif category not in CATEGORIES:
        issues.append(f"invalid category: {category}")

    try:
        start = float(candidate.get("start", -1))
        end = float(candidate.get("end", -1))
    except (TypeError, ValueError):
        issues.append("invalid segment values")
    else:
        if (
            start < 0
            or end > scan.get("duration", 0) + 0.001
            or not 1 <= end - start <= 6
        ):
            issues.append(f"invalid segment: {start}-{end}")

    confidence = candidate.get("category_confidence")
    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool):
        issues.append("category confidence not provided")
    elif not 0 <= confidence <= 1:
        issues.append("category confidence outside 0-1")
    tags = candidate.get("tags")
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        issues.append("tags must be a string list")
    quality = candidate.get("quality_score")
    if not isinstance(quality, int) or isinstance(quality, bool):
        issues.append("quality score not provided")
    elif not 0 <= quality <= 100:
        issues.append("quality score outside 0-100")
    elif quality < 70 and candidate.get("quality_approved") is not True:
        issues.append("quality requires approval")
    quality_issues = candidate.get("quality_issues")
    if not isinstance(quality_issues, list) or any(
        not isinstance(issue, str) for issue in quality_issues
    ):
        issues.append("quality issues must be a string list")

    if scan.get("width", 0) > scan.get("height", 0):
        crop = candidate.get("crop")
        if not isinstance(crop, dict):
            issues.append("landscape crop not provided")
        else:
            focal_x = crop.get("focal_x")
            if (
                not isinstance(focal_x, (int, float))
                or isinstance(focal_x, bool)
                or not 0 <= focal_x <= 1
            ):
                issues.append("landscape focal_x is invalid")
            crop_confidence = crop.get("confidence")
            if (
                not isinstance(crop_confidence, (int, float))
                or isinstance(crop_confidence, bool)
                or not 0 <= crop_confidence <= 1
            ):
                issues.append("landscape crop confidence is invalid")
            elif (
                crop_confidence < 0.75 or crop.get("review_required") is True
            ) and crop.get("approved") is not True:
                issues.append("landscape crop requires approval")
    return issues


def _seconds(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".")


def build_ffmpeg_command(
    source: Path,
    output: Path,
    start: float,
    end: float,
    width: int = 1080,
    height: int = 1920,
    focal_x=None,
) -> list:
    video_filter = (
        "scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,fps=30"
    )
    if width > height:
        if focal_x is None:
            raise ValueError("landscape focal_x is required")
        crop_width = round((height * 9 / 16) / 2) * 2
        crop_x = round(float(focal_x) * width - crop_width / 2)
        crop_x = max(0, min(crop_x, width - crop_width))
        video_filter = (
            f"crop={crop_width}:{height}:{crop_x}:0,"
            "scale=1080:1920,fps=30"
        )
    return [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-i",
        str(source),
        "-ss",
        _seconds(start),
        "-t",
        _seconds(end - start),
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-vf",
        video_filter,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-movflags",
        "+faststart",
        str(output),
    ]


def _run_ffmpeg(command: list) -> None:
    result = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "ffmpeg failed")


def build_materials(job_dir: Path, run=None) -> dict:
    run = run or _run_ffmpeg
    materials_dir = job_dir / "materials"
    scan = json.loads((materials_dir / "scan.json").read_text())
    selection = json.loads((materials_dir / "selection.json").read_text())
    source_dir = Path(scan["source_dir"])
    source_root = source_dir.resolve()
    sources = {item["source_file"]: item for item in scan["files"]}
    candidates = selection["candidates"]
    clips = []
    rejected = list(selection.get("rejected", []))
    for candidate in candidates:
        source_file = candidate.get("source_file")
        source = sources.get(source_file)
        if source is None:
            rejected.append(
                {"source_file": source_file, "issues": ["source not scanned"]}
            )
            continue
        issues = candidate_issues(source, candidate)
        source_path = (source_dir / source_file).resolve()
        try:
            source_path.relative_to(source_root)
        except ValueError:
            issues.append("source path outside source directory")
        if not source_path.is_file():
            issues.append("source file not found")
        if issues:
            rejected.append(
                {
                    "candidate_id": candidate.get("candidate_id"),
                    "source_file": source_file,
                    "issues": issues,
                }
            )
            continue

        clip_id = f"clip_{len(clips) + 1:03d}"
        category = candidate["category"]
        output_dir = materials_dir / "clips" / category
        output_dir.mkdir(parents=True, exist_ok=True)
        output = output_dir / f"{clip_id}.mp4"
        partial = output_dir / f"{clip_id}.part.mp4"
        start = float(candidate["start"])
        end = float(candidate["end"])
        crop = candidate.get("crop", {})
        try:
            run(
                build_ffmpeg_command(
                    source_path,
                    partial,
                    start,
                    end,
                    width=source["width"],
                    height=source["height"],
                    focal_x=crop.get("focal_x"),
                )
            )
            if not partial.is_file():
                raise RuntimeError("ffmpeg produced no output")
            partial.replace(output)
        except (OSError, RuntimeError, ValueError) as error:
            partial.unlink(missing_ok=True)
            rejected.append(
                {
                    "candidate_id": candidate.get("candidate_id"),
                    "source_file": source_file,
                    "issues": [f"build failed: {error}"],
                }
            )
            continue

        clips.append(
            {
                "clip_id": clip_id,
                "candidate_id": candidate["candidate_id"],
                "file": output.relative_to(job_dir).as_posix(),
                "source_file": source_file,
                "source_start": start,
                "source_end": end,
                "category": category,
                "suggested_category": candidate.get("suggested_category"),
                "category_confidence": candidate.get("category_confidence"),
                "tags": candidate.get("tags", []),
                "quality_score": candidate.get("quality_score"),
                "quality_issues": candidate.get("quality_issues", []),
                "crop_mode": crop.get("mode", "center"),
                "crop_confidence": crop.get("confidence"),
                "review_status": "approved",
                "duration": end - start,
                "width": 1080,
                "height": 1920,
                "fps": 30.0,
                "has_audio": source["has_audio"],
                "sha256": source["sha256"],
                "licensed": True,
                "status": "ready",
                "issues": [],
                "usage_count": 0,
            }
        )

    result = {"version": "2.0", "clips": clips, "rejected": rejected}
    _write_json(materials_dir / "materials.json", result)
    write_material_report(job_dir)
    return result


def parse_probe(payload: dict, duration_default=None) -> dict:
    streams = payload.get("streams", [])
    video = next(
        (stream for stream in streams if stream.get("codec_type") == "video"),
        None,
    )
    if not video:
        raise ValueError("video stream not found")

    width = int(video["width"])
    height = int(video["height"])
    rotation = int(video.get("tags", {}).get("rotate", 0))
    for side_data in video.get("side_data_list", []):
        if "rotation" in side_data:
            rotation = int(side_data["rotation"])
            break
    if abs(rotation) % 180 == 90:
        width, height = height, width

    frame_rate = video.get("avg_frame_rate") or video.get("r_frame_rate")
    fps = float(Fraction(frame_rate)) if frame_rate and frame_rate != "0/0" else 0
    duration = payload.get("format", {}).get("duration") or video.get("duration")
    if duration is None and duration_default is None:
        raise ValueError("duration not found")

    return {
        "duration": float(duration if duration is not None else duration_default),
        "width": width,
        "height": height,
        "fps": fps,
        "has_audio": any(
            stream.get("codec_type") == "audio" for stream in streams
        ),
    }


def probe_media(path: Path, *, is_image: bool = False) -> dict:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "ffprobe failed")
    return parse_probe(
        json.loads(result.stdout),
        duration_default=1.0 if is_image else None,
    )


def scan_materials(job_dir: Path, source_dir: Path, probe=None) -> dict:
    probe = probe or probe_media
    media = sorted(
        (
            path
            for path in source_dir.rglob("*")
            if path.is_file() and path.suffix.lower() in MEDIA_EXTENSIONS
        ),
        key=lambda path: path.relative_to(source_dir).as_posix().casefold(),
    )
    seen_hashes = {}
    files = []
    for path in media:
        relative = path.relative_to(source_dir).as_posix()
        digest = sha256_file(path)
        duplicate_of = seen_hashes.get(digest)
        seen_hashes.setdefault(digest, relative)
        issues = []
        try:
            metadata = probe(path)
        except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
            metadata = {}
            issues.append(f"probe failed: {error}")
        files.append(
            {
                "source_file": relative,
                "sha256": digest,
                "duplicate_of": duplicate_of,
                "issues": issues,
                **metadata,
            }
        )

    result = {
        "version": "1.0",
        "source_dir": str(source_dir.resolve()),
        "files": files,
    }
    _write_json(job_dir / "materials" / "scan.json", result)
    _write_json(
        job_dir / "materials" / "selection.json",
        {
            "version": "2.0",
            "candidates": [],
            "rejected": [],
        },
    )
    write_material_report(job_dir)
    return result


def check_materials(job_dir: Path) -> list:
    path = job_dir / "materials" / "materials.json"
    if not path.is_file():
        return ["materials.json not found"]
    try:
        payload = json.loads(path.read_text())
    except json.JSONDecodeError as error:
        return [f"invalid materials.json: {error}"]
    if not isinstance(payload, dict):
        return ["materials.json must be an object"]
    if not isinstance(payload.get("clips"), list):
        return ["clips must be a list"]

    errors = []
    for index, clip in enumerate(payload["clips"]):
        if not isinstance(clip, dict):
            errors.append(f"clip {index} must be an object")
            continue
        missing = REQUIRED_CLIP_FIELDS - set(clip)
        if missing:
            errors.append(
                f"clip {index} missing fields: {', '.join(sorted(missing))}"
            )
            continue
        if clip["category"] not in CATEGORIES:
            errors.append(f"{clip['clip_id']}: invalid category")
        if clip["licensed"] is not True:
            errors.append(f"{clip['clip_id']}: license not confirmed")
        if clip["status"] != "ready":
            errors.append(f"{clip['clip_id']}: status is not ready")
        if clip["review_status"] != "approved":
            errors.append(f"{clip['clip_id']}: review is not approved")
        if not isinstance(clip["quality_score"], int) and clip["quality_score"] is not None:
            errors.append(f"{clip['clip_id']}: invalid quality score")
        if not (1 <= clip["duration"] <= 6):
            errors.append(f"{clip['clip_id']}: duration outside 1-6 seconds")
        if (clip["width"], clip["height"], clip["fps"]) != (1080, 1920, 30.0):
            errors.append(f"{clip['clip_id']}: output format is not standardized")
        if not (job_dir / clip["file"]).is_file():
            errors.append(f"{clip['clip_id']}: output file not found")
    return errors


def write_material_report(job_dir: Path) -> None:
    materials_dir = job_dir / "materials"
    scan_path = materials_dir / "scan.json"
    if not scan_path.is_file():
        return
    scan = json.loads(scan_path.read_text())
    selection_path = materials_dir / "selection.json"
    selection_payload = (
        json.loads(selection_path.read_text())
        if selection_path.is_file()
        else {"candidates": []}
    )
    materials_path = materials_dir / "materials.json"
    built = (
        json.loads(materials_path.read_text())
        if materials_path.is_file()
        else {"clips": [], "rejected": []}
    )
    files = scan["files"]
    candidates = selection_payload.get("candidates", [])
    pending = sum(
        item.get("category") is None
        or item.get("licensed") is not True
        or item.get("quality_score") is None
        for item in candidates
    )
    reviewed = sum(
        item.get("quality_score") is not None
        and item.get("category_confidence") is not None
        for item in candidates
    )
    crop_review = sum(
        item.get("crop", {}).get("review_required") is True
        and item.get("crop", {}).get("approved") is not True
        for item in candidates
    )
    quality_review = sum(
        isinstance(item.get("quality_score"), int)
        and item["quality_score"] < 70
        and item.get("quality_approved") is not True
        for item in candidates
    )
    candidate_count = len(candidates)
    categories = {clip["category"] for clip in built.get("clips", [])}
    gaps = ", ".join(sorted(CATEGORIES - categories)) or "None"
    report = (
        "# Material Report\n\n"
        f"- Scanned: {len(files)}\n"
        f"- Exact duplicates: {sum(bool(item['duplicate_of']) for item in files)}\n"
        f"- Probe failures: {sum(bool(item['issues']) for item in files)}\n"
        f"- Candidates: {candidate_count}\n"
        f"- AI reviewed: {reviewed}\n"
        f"- Crop review required: {crop_review}\n"
        f"- Quality review required: {quality_review}\n"
        f"- Pending confirmation: {pending}\n"
        f"- Built: {len(built.get('clips', []))}\n"
        f"- Rejected: {len(built.get('rejected', []))}\n"
        f"- Category gaps: {gaps}\n"
    )
    (materials_dir / "material_report.md").write_text(report, encoding="utf-8")
