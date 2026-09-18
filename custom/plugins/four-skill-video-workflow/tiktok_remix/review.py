"""Deterministic, read-only desktop review pages for V2 Jobs."""

import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from html import escape
from pathlib import Path
from urllib.parse import quote

from .framework import schema_matches as _schema_ok
from .io import atomic_write_text
from .state import SAFE_ID, checkpoint_path, read_approval


GATES = {
    "gate_01": (("01_research",), "输入、商品事实与版权"),
    "gate_02": (("02_proposal", "03_script"), "创意方向、脚本与主张"),
    "gate_03": (("04_scene_plan",), "分镜、素材匹配与时间"),
    "gate_04": (("05_assets_audio",), "口播、字幕、BGM 与 SFX"),
    "gate_05": (("06_edit", "07_compose"), "粗剪与动态包装"),
    "gate_06": (("08_capcut_final",), "CapCut 回读与成片"),
}
_MEDIA = {".mp4", ".mov", ".mkv", ".webm", ".mp3", ".wav", ".m4a", ".png", ".jpg", ".jpeg"}
_STAGES = {stage for stages, _ in GATES.values() for stage in stages}
_VALIDATED_STATUSES = {"completed", "awaiting_approval", "approved"}


def review_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _validate_review_html(html: str) -> None:
    scripts = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
    if not scripts:
        raise ValueError("review JavaScript is missing")
    node = shutil.which("node")
    if node is None:
        raise ValueError("review JavaScript validation requires node")
    for script in scripts:
        result = subprocess.run(
            [node, "--check"], input=script, text=True,
            capture_output=True, check=False,
        )
        if result.returncode:
            raise ValueError(f"review JavaScript is invalid: {result.stderr.strip()}")
    if '<article class="candidate-card"' in html:
        required = (
            "data-material-search", 'data-filter="all"',
            'data-filter="product_mismatch"', 'data-filter="Proof/Expert"',
            'data-filter="Hair Texture"', 'data-filter="Problem"',
            'data-filter="quality"', 'data-filter="risk"',
            'data-filter="status"',
        )
        if any(value not in html for value in required):
            raise ValueError("Gate 1 review controls are incomplete")


def validate_review_page(path: Path) -> Path:
    path = Path(path)
    _validate_review_html(path.read_text(encoding="utf-8"))
    return path


def _json_object(path: Path):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _job_path(job_dir: Path, value: object) -> Path:
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise ValueError("invalid review path")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("invalid review path")
    root = Path(job_dir).resolve()
    path = root.joinpath(*parts).resolve()
    if os.path.commonpath((str(root), str(path))) != str(root):
        raise ValueError("invalid review path")
    return path


def _load_job(job_dir: Path) -> dict:
    payload = _json_object(_job_path(job_dir, "job.json"))
    if payload is None or not SAFE_ID.fullmatch(str(payload.get("job_id", ""))):
        raise ValueError("invalid job")
    return payload


def _checkpoints(job_dir: Path, job_id: str, overrides=None):
    checkpoints, risks = {}, []
    overrides = overrides or {}
    for gate_id, (stages, _) in GATES.items():
        for stage_id in stages:
            if stage_id in overrides:
                checkpoints[stage_id] = overrides[stage_id]
                continue
            path = checkpoint_path(job_dir, stage_id)
            if not path.exists():
                continue
            payload = _json_object(path)
            if payload is None:
                risks.append((gate_id, f"Checkpoint 损坏：{stage_id}"))
            elif payload.get("job_id") != job_id or payload.get("stage_id") != stage_id:
                risks.append((gate_id, f"Checkpoint 归属异常：{stage_id}"))
            elif payload.get("status") in _VALIDATED_STATUSES and not _outputs_valid(job_dir, payload):
                risks.append((gate_id, f"验证证据无效：{stage_id}"))
            else:
                checkpoints[stage_id] = payload
    return checkpoints, risks


def _outputs_valid(job_dir: Path, checkpoint: dict) -> bool:
    from .workflow import _valid_outputs
    return _valid_outputs(job_dir, checkpoint)


def _errors(job_dir: Path, job_id: str, checkpoints: dict):
    risks = []
    for candidate in sorted(_job_path(job_dir, "state/errors").glob("error_*.json")):
        if candidate.name.endswith(".hyperframes.json"):
            continue
        path = _job_path(job_dir, f"state/errors/{candidate.name}")
        payload = _json_object(path)
        if payload is None:
            risks.append(("", "错误记录损坏"))
            continue
        error_id, stage_id = payload.get("error_id"), payload.get("stage_id")
        if payload.get("job_id") != job_id or stage_id not in _STAGES:
            risks.append(("", "错误记录归属异常"))
        elif not isinstance(error_id, str) or not SAFE_ID.fullmatch(error_id):
            risks.append(("", "错误记录损坏"))
        else:
            checkpoint = checkpoints.get(stage_id)
            try:
                error_at = datetime.fromisoformat(str(payload.get("occurred_at", "")).replace("Z", "+00:00"))
                finished_at = datetime.fromisoformat(str(checkpoint.get("finished_at", "")).replace("Z", "+00:00"))
                resolved = (checkpoint.get("status") in _VALIDATED_STATUSES
                            and checkpoint.get("validation", {}).get("status") == "passed"
                            and finished_at > error_at)
            except (AttributeError, TypeError, ValueError):
                resolved = False
            if resolved:
                continue
            risks.append(("", f"{error_id} · {stage_id}"))
    return risks


def _inputs(job_dir: Path):
    items, risks = [], []
    for relative in ("inputs/manifest.json", "inputs/references.json", "inputs/brief.json"):
        path = _job_path(job_dir, relative)
        if not path.is_file():
            risks.append(("", f"输入缺失：{relative}"))
        elif _json_object(path) is None:
            risks.append(("", f"输入损坏：{relative}"))
        else:
            items.append((relative, review_sha256(path)))
    product = _job_path(job_dir, "product.md")
    if product.is_file():
        items.append(("product.md", review_sha256(product)))
    else:
        risks.append(("", "输入缺失：product.md"))
    return items, risks


def _approval_states(job_dir: Path):
    states, risks = {}, []
    job_id = _load_job(job_dir)["job_id"]
    for gate_id in GATES:
        path = _job_path(job_dir, f"state/approvals/{gate_id}.json")
        if not path.exists():
            states[gate_id] = "missing"
        else:
            payload = _json_object(path)
            if payload is None or not _approval_payload_valid(job_dir, payload, job_id, gate_id):
                states[gate_id] = "corrupt"
                risks.append((gate_id, f"Approval 损坏：{gate_id}"))
            elif approval_is_current(job_dir, gate_id):
                states[gate_id] = "current"
            else:
                states[gate_id] = "invalid"
                risks.append((gate_id, f"Approval 已失效：{gate_id}"))
    return states, risks


def _approval_payload_valid(job_dir: Path, payload: dict, job_id: str, gate_id: str) -> bool:
    from .state import _require_approval_payload
    try:
        parsed_gate, _ = _require_approval_payload(job_dir, payload)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    return (
        payload.get("schema_version") == "1.0.0"
        and payload.get("approval_id") == f"approval_{gate_id}"
        and payload.get("job_id") == job_id
        and payload.get("gate_id") == gate_id
        and parsed_gate == gate_id
    )


def _gate_awaiting(checkpoints: dict, gate_id: str) -> bool:
    stages = GATES[gate_id][0]
    waiting = [index for index, stage in enumerate(stages)
               if (checkpoints.get(stage) or {}).get("status") == "awaiting_approval"]
    if not waiting:
        return False
    current = max(waiting)
    if any((checkpoints.get(stage) or {}).get("status") not in {"completed", "approved", "awaiting_approval"}
           for stage in stages[:current]):
        return False
    return all(checkpoints.get(stage) is None or checkpoints[stage].get("status") == "pending"
               for stage in stages[current + 1:])


def _checkpoint_status(checkpoints, gate_id, approvals=None):
    approvals = approvals or {}
    present = [checkpoints[stage] for stage in GATES[gate_id][0] if stage in checkpoints]
    if not present:
        return "未开始"
    states = {item.get("status") for item in present}
    if states & {"failed", "stale"}:
        return "有异常"
    if approvals.get(gate_id) == "current":
        return "已批准"
    if approvals.get(gate_id) in {"invalid", "corrupt"}:
        return "已失效"
    if _gate_awaiting(checkpoints, gate_id):
        return "待审批"
    if states & {"pending", "running"}:
        return "未开始"
    return "已处理"


def _existing_gates(job_dir: Path) -> set:
    return {
        gate_id for gate_id in GATES
        if _job_path(job_dir, f"reviews/{gate_id}/index.html").is_file()
    }


def _gate_one_product_facts(job_dir: Path) -> str:
    payload = _json_object(_job_path(job_dir, "artifacts/01_research/product_facts.json"))
    if payload is None:
        return '<section class="facts-review"><h2>商品事实与表达授权</h2><p class="material-empty">商品事实产物尚不可用。</p></section>'
    facts = payload.get("facts")
    claims = payload.get("claim_authorizations")
    if not isinstance(facts, list) or not isinstance(claims, list):
        return '<section class="facts-review"><h2>商品事实与表达授权</h2><p class="material-empty">商品事实产物格式无效。</p></section>'
    fact_rows = []
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        source_ids = fact.get("source_ids")
        source_text = ", ".join(value for value in source_ids if isinstance(value, str)) if isinstance(source_ids, list) else "—"
        fact_rows.append(
            f'<li><code>{escape(str(fact.get("fact_id", "—")))}</code> · {escape(str(fact.get("statement", "—")))}'
            f'<br><small>状态：{escape(str(fact.get("status", "—")))} · 来源：{escape(source_text or "—")}</small></li>'
        )
    claim_rows = []
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        source_fact_ids = claim.get("source_fact_ids")
        risk_labels = claim.get("risk_labels")
        source_text = ", ".join(value for value in source_fact_ids if isinstance(value, str)) if isinstance(source_fact_ids, list) else "—"
        risk_text = ", ".join(value for value in risk_labels if isinstance(value, str)) if isinstance(risk_labels, list) else "—"
        status = "允许" if claim.get("authorized") is True else "不允许"
        claim_rows.append(
            f'<li><code>{escape(str(claim.get("claim_id", "—")))}</code> · {escape(str(claim.get("claim", "—")))}'
            f'<br><small>状态：{status} · 事实依据：{escape(source_text or "—")} · 风险：{escape(risk_text or "—")}</small></li>'
        )
    return (
        '<section class="facts-review"><h2>商品事实与表达授权</h2>'
        f'<div class="material-metrics"><strong>{len(facts)}</strong> 条事实 · <strong>{len(claims)}</strong> 条表达授权</div>'
        f'<h3>可见事实</h3><ul>{"".join(fact_rows) or "<li>无</li>"}</ul>'
        f'<h3>表达授权</h3><ul>{"".join(claim_rows) or "<li>无</li>"}</ul></section>'
    )


def _gate_one_materials(job_dir: Path, media_prefix: str) -> tuple[str, dict]:
    """Render only job-local research candidates; source originals stay external."""
    payload = _json_object(_job_path(job_dir, "artifacts/01_research/materials.json"))
    if payload is None:
        return '<p class="material-empty">素材清单尚不可用。</p>', {}
    candidates = payload.get("candidates")
    rejected = payload.get("rejected")
    if not isinstance(candidates, list) or not isinstance(rejected, list):
        return '<p class="material-empty">素材清单格式无效。</p>', {}
    counts = {
        "total": len(candidates),
        "ineligible": sum(item.get("selection_status") == "ineligible" for item in candidates if isinstance(item, dict)),
        "rejected": len(rejected),
    }
    cards = []
    for item in candidates:
        if not isinstance(item, dict):
            continue
        source = str(item.get("source_file", ""))
        candidate_id = str(item.get("candidate_id", ""))
        primary = str(item.get("primary_use") or "未分类")
        tags = [str(value) for value in item.get("tags", []) if isinstance(value, str)]
        risks = [str(value) for value in item.get("risk_labels", []) if isinstance(value, str)]
        reasons = [str(value) for value in item.get("visible_reasons", []) if isinstance(value, str)]
        status = str(item.get("selection_status", "unknown"))
        try:
            start_us, end_us = int(item.get("start_us")), int(item.get("end_us"))
        except (TypeError, ValueError):
            start_us, end_us = 0, 0
        quality = item.get("quality_score")
        quality_text = str(quality) if isinstance(quality, int) else "未评分"
        contact_sheet = item.get("contact_sheet")
        try:
            preview = _job_path(job_dir, contact_sheet)
            preview_url = media_prefix + quote(str(contact_sheet), safe="/") if preview.is_file() else ""
        except ValueError:
            preview_url = ""
        search = " ".join([candidate_id, source, primary, *tags, *risks, *reasons, status]).lower()
        labels = " ".join(tags + risks + [primary, status])
        preview_html = (
            f'<img loading="lazy" src="{escape(preview_url, quote=True)}" alt="{escape(candidate_id, quote=True)} 联系表">'
            if preview_url else '<div class="material-empty">联系表不可用</div>'
        )
        cards.append(
            f'<article class="candidate-card" data-candidate-card data-search="{escape(search, quote=True)}" '
            f'data-labels="{escape(labels, quote=True)}" data-quality="{escape(quality_text, quote=True)}" '
            f'data-risk="{escape(" ".join(risks), quote=True)}" data-status="{escape(status, quote=True)}">'
            f'<div class="candidate-preview">{preview_html}</div><div class="candidate-detail">'
            f'<h3>{escape(candidate_id)}</h3><code>{escape(source)}</code>'
            f'<dl><dt>源区间</dt><dd>{start_us}–{end_us} µs</dd><dt>主用途</dt><dd>{escape(primary)}</dd>'
            f'<dt>辅助标签</dt><dd>{escape(", ".join(tags) or "—")}</dd>'
            f'<dt>可见理由</dt><dd>{escape("；".join(reasons) or "—")}</dd>'
            f'<dt>质量 / 优先级</dt><dd>{escape(quality_text)} / {escape(str(item.get("priority", "normal")))}</dd>'
            f'<dt>合规风险</dt><dd>{escape(", ".join(risks) or "—")}</dd>'
            f'<dt>录用状态</dt><dd>{escape(status)}</dd></dl></div></article>'
        )
    baseline = _json_object(_job_path(job_dir, "evidence/baseline-70-32-to-v2.json")) or {}
    transitions = baseline.get("summary") if isinstance(baseline.get("summary"), dict) else {}
    transition_text = " · ".join(f"{escape(str(key))}: {escape(str(value))}" for key, value in sorted(transitions.items()))
    return (
        f'<section class="materials-review"><h2>素材候选审核</h2>'
        f'<div class="material-metrics"><strong>{counts["total"]}</strong> 候选 · '
        f'<strong>{counts["total"] - counts["ineligible"]}</strong> 待人工录用 · '
        f'<strong>{counts["ineligible"]}</strong> 商品不符/不可录用 · '
        f'<strong>{counts["rejected"]}</strong> 技术拒绝</div>'
        f'<p class="material-metrics"><strong>旧 Gate B 70/32 对账：</strong>{transition_text or "待生成"}</p>'
        '<div class="materials-controls"><input type="search" data-material-search placeholder="搜索文件、标签、风险或理由">'
        '<button type="button" data-filter="all">全部</button><button type="button" data-filter="product_mismatch">商品不符</button>'
        '<button type="button" data-filter="Proof/Expert">Proof/Expert</button><button type="button" data-filter="Hair Texture">Hair Texture</button>'
        '<button type="button" data-filter="Problem">Problem</button><button type="button" data-filter="quality">质量低于 70</button>'
        '<button type="button" data-filter="risk">有风险</button><button type="button" data-filter="status">不可录用</button></div>'
        f'<div class="candidate-grid">{"".join(cards)}</div></section>', counts,
    )


def _gate_one_v3_data(job_dir: Path):
    paths = [
        _job_path(job_dir, f"artifacts/01_research/{name}.json")
        for name in ("asset_classification", "shot_manifest", "selection")
    ]
    present = [path.is_file() for path in paths]
    if not any(present):
        return [], [], {}, ["V3 工作台未生成"]
    if not all(present):
        return [], [], {}, ["V3 素材、镜头或选择清单不完整"]
    documents = [_json_object(path) for path in paths]
    if any(document is None for document in documents):
        return [], [], {}, ["V3 素材、镜头或选择清单损坏"]
    shot_rows = documents[1].get("shots")
    if isinstance(shot_rows, list) and any(
        isinstance(text, dict)
        and text.get("kind") in {"original_subtitle", "promotion", "watermark"}
        and text.get("handling") not in {"blur", "crop", "cover", "repackage"}
        for shot in shot_rows if isinstance(shot, dict)
        for text in shot.get("embedded_text", []) if isinstance(shot.get("embedded_text"), list)
    ):
        return [], [], {}, ["画面文字处理指令无效"]
    schema_root = Path(__file__).parents[1] / "schemas"
    schemas = [
        _json_object(schema_root / name) for name in (
            "asset-classification.schema.json", "shot-manifest.schema.json",
            "selection-v3.schema.json",
        )
    ]
    legacy_workbench_contract = isinstance(documents[2].get("selections"), list)
    if not legacy_workbench_contract and any(
        not _schema_ok(document, schema)
        for document, schema in zip(documents, schemas)
    ):
        return [], [], {}, ["V3 素材、镜头或选择清单不符合 schema"]
    assets, shots, selection_rows = (
        documents[0]["assets"], documents[1]["shots"], documents[2]["selections"]
    )
    errors, asset_ids, shot_ids, selections = [], set(), set(), {}
    for asset in assets:
        if asset["source_id"] in asset_ids:
            errors.append("V3 source_id 重复")
        asset_ids.add(asset["source_id"])
    for shot in shots:
        if shot["shot_id"] in shot_ids:
            errors.append("V3 shot_id 重复")
        if shot["source_id"] not in asset_ids:
            errors.append("V3 镜头没有所属素材")
        shot_ids.add(shot["shot_id"])
    for selection in selection_rows:
        shot_id = selection["shot_id"]
        if shot_id in selections:
            errors.append("V3 selection shot_id 重复")
            continue
        expected = {
            "pending_review": (False, False), "adopted": (True, True),
            "ineligible": (False, False),
        }[selection["status"]]
        if (selection["adopted"], selection["eligible_for_downstream"]) != expected:
            errors.append("V3 selection 状态冲突")
        selections[shot_id] = selection
    if shot_ids - selections.keys():
        errors.append("V3 镜头缺少 selection")
    if selections.keys() - shot_ids:
        errors.append("V3 selection 引用了未知镜头")
    for shot in shots:
        selection = selections.get(shot["shot_id"])
        if (
            shot["product_identity"]["status"] == "other" and selection
            and (selection["adopted"] or selection["eligible_for_downstream"])
        ):
            errors.append("V3 错商品镜头与 selection 冲突")
    if errors:
        return [], [], {}, sorted(set(errors))
    return (
        sorted(assets, key=lambda item: item["source_id"]),
        sorted(shots, key=lambda item: (
            item["source_id"], item["source_range"]["start_us"], item["shot_id"]
        )),
        selections,
        [],
    )


def _gate_one_media_url(job_dir: Path, media_prefix: str, relative: object) -> str:
    try:
        return (
            media_prefix + quote(relative, safe="/")
            if _job_path(job_dir, relative).is_file() else ""
        )
    except ValueError:
        return ""


def _gate_one_v3_workbench(job_dir: Path, media_prefix: str):
    selection = _json_object(_job_path(job_dir, "artifacts/01_research/selection.json"))
    if isinstance(selection, dict) and "asset_decisions" in selection:
        return None
    assets, shots, selections, errors = _gate_one_v3_data(job_dir)
    if errors == ["V3 工作台未生成"]:
        return None
    if errors:
        rows = "".join(f"<li>{escape(error)}</li>" for error in errors)
        return f'<section class="materials-review"><h2>V3 审核台阻断</h2><ul class="risk">{rows}</ul></section>'
    asset_rows, asset_panels = [], []
    for asset in assets:
        source_id = asset["source_id"]
        source_shots = [shot for shot in shots if shot["source_id"] == source_id]
        shot_selections = [selections[shot["shot_id"]] for shot in source_shots]
        asset_status = (
            "pending_review" if not shot_selections
            else "adopted" if any(item["adopted"] for item in shot_selections)
            else "ineligible" if all(item["status"] == "ineligible" for item in shot_selections)
            else "pending_review"
        )
        asset_rows.append(
            f'<button type="button" class="{"" if asset_rows else "active"}" data-asset-card '
            f'data-source-id="{escape(source_id, quote=True)}" '
            f'data-status="{asset_status}"><strong>{escape(asset["source_file"])}</strong>'
            f'<small>{escape(asset["logical_directory"])} · {len(source_shots)} 个镜头</small></button>'
        )
        preview_url = _gate_one_media_url(
            job_dir, media_prefix, source_shots[0]["contact_sheet"]
        ) if source_shots else ""
        preview = (
            f'<img loading="lazy" src="{escape(preview_url, quote=True)}" alt="素材代表联系表">'
            if preview_url else '<p class="material-empty">代表联系表不可用</p>'
        )
        proportions = " · ".join(
            f'{item["context"]} {item["share"]:.0%}' for item in asset["context_proportions"]
        ) or "—"
        evidence = "；".join(asset["visible_evidence"]) or "—"
        wrong = sum(shot["product_identity"]["status"] == "other" for shot in source_shots)
        ambiguous = sum(shot["product_identity"]["status"] == "ambiguous" for shot in source_shots)
        text_risks = sum(bool(shot["embedded_text"]) for shot in source_shots)
        asset_panels.append(
            f'<article class="gate-one-panel" data-asset-panel data-source-id="{escape(source_id, quote=True)}"'
            f'{" hidden" if asset_panels else ""}>'
            f'<div class="gate-one-main"><div class="gate-one-queue-detail">{preview}</div>'
            f'<div><h3>{escape(asset["source_file"])}</h3>'
            f'<dl><dt>主语境</dt><dd>{escape(asset["primary_context"])}</dd>'
            f'<dt>语境占比</dt><dd>{escape(proportions)}</dd>'
            f'<dt>主细分</dt><dd>{escape(str(asset["primary_subcategory"]))}</dd>'
            f'<dt>逻辑目录</dt><dd>{escape(asset["logical_directory"])}</dd>'
            f'<dt>分类依据</dt><dd>{escape(evidence)}</dd></dl></div></div>'
            f'<aside class="gate-one-decision"><h3>同源镜头</h3><strong>{len(source_shots)}</strong> 个'
            f'<p>错商品 {wrong} · 身份不确定 {ambiguous} · 文字风险 {text_risks}</p>'
            f'<p>汇总状态：{asset_status}</p></aside></article>'
        )
    shot_rows, shot_panels = [], []
    for shot in shots:
        selection = selections[shot["shot_id"]]
        source_range = shot["source_range"]
        identity = shot["product_identity"]
        reasons = selection["rejection_reasons"]
        embedded_text = shot["embedded_text"]
        flags = {
            "wrong_product": identity["status"] == "other" or "confirmed_other_product" in reasons,
            "ambiguous": identity["status"] == "ambiguous",
            "embedded_text": any(
                item["kind"] in {"original_subtitle", "promotion", "watermark"}
                for item in embedded_text
            ),
            "bad_packshot": "Product" in shot["suitable_tasks"] and (
                identity["status"] != "target" or shot["brand_readable"] is not True
                or shot["shot_size"] not in {"close_up", "medium"}
                or shot["occlusion"] in {"severe", "unknown"}
            ),
        }
        search = " ".join((
            shot["source_file"], shot["shot_id"], identity["status"], shot["action_phase"],
            str(shot["body_part"] or ""), *(item["kind"] for item in embedded_text),
            *shot["risk_labels"], *reasons,
        )).lower()
        attributes = " ".join(
            f'data-{name.replace("_", "-")}="{int(value)}"' for name, value in flags.items()
        )
        shot_rows.append(
            f'<button type="button" class="{"" if shot_rows else "active"}" data-shot-card '
            f'data-shot-id="{escape(shot["shot_id"], quote=True)}" '
            f'data-search="{escape(search, quote=True)}" data-action="{escape(shot["action_phase"], quote=True)}" '
            f'data-body="{escape(str(shot["body_part"] or "unmarked"), quote=True)}" '
            f'data-status="{escape(selection["status"], quote=True)}" {attributes}>'
            f'<strong>{escape(shot["source_file"])}</strong><small>'
            f'{source_range["start_us"]}–{source_range["end_us"]} µs · '
            f'{escape(selection["status"])}</small></button>'
        )
        verification = shot["verification"]
        evidence = []
        for label, key in (("起始帧", "start_frame"), ("中间帧", "middle_frame"), ("结束帧", "end_frame")):
            relative = verification[key]
            url = _gate_one_media_url(job_dir, media_prefix, relative)
            evidence.append(
                f'<figure><figcaption>{label} · {escape(str(relative))}</figcaption>'
                + (f'<img loading="lazy" src="{escape(url, quote=True)}" alt="{label}">' if url else '<p class="material-empty">证据不可用</p>')
                + '</figure>'
            )
        preview_relative = verification["short_preview"]
        preview_url = _gate_one_media_url(job_dir, media_prefix, preview_relative)
        evidence.append(
            f'<figure><figcaption>短预览 · {escape(str(preview_relative))}</figcaption>'
            + (f'<video controls preload="metadata" src="{escape(preview_url, quote=True)}"></video>' if preview_url else '<p class="material-empty">预览不可用</p>')
            + '</figure>'
        )
        text_rows = "".join(
            f'<li class="gate-one-remediation"><strong>{escape(item["kind"])}</strong> · {escape(str(item["text"] or "—"))} '
            f'· 处理：{escape(item["handling"])}</li>' for item in shot["embedded_text"]
        ) or '<li>无原字幕、促销文字或水印</li>'
        reason_text = ", ".join(reasons) or "—"
        adopted = str(selection["adopted"]).lower()
        downstream = str(selection["eligible_for_downstream"]).lower()
        downstream_eligible = selection["adopted"] and selection["eligible_for_downstream"]
        shot_panels.append(
            f'<article class="gate-one-panel" data-shot-panel data-shot-id="{escape(shot["shot_id"], quote=True)}" '
            f'data-downstream-eligible="{int(downstream_eligible)}"{" hidden" if shot_panels else ""}>'
            f'<div class="gate-one-main"><div class="gate-one-evidence-strip">{"".join(evidence)}</div>'
            f'<div><h3>{escape(shot["shot_id"])}</h3><code>{escape(shot["source_file"])}</code>'
            f'<dl><dt>商品身份</dt><dd>{escape(identity["status"])} · {identity["confidence"]:.2f} · '
            f'{escape("；".join(identity["evidence"]) or "—")}</dd>'
            f'<dt>品牌可读</dt><dd>{escape(str(shot["brand_readable"]))}</dd>'
            f'<dt>动作 / 部位</dt><dd>{escape(shot["action_phase"])} / {escape(str(shot["body_part"] or "未标记"))}</dd>'
            f'<dt>景别 / 遮挡</dt><dd>{escape(shot["shot_size"])} / {escape(shot["occlusion"])}</dd>'
            f'<dt>适用任务</dt><dd>{escape(", ".join(shot["suitable_tasks"]) or "—")}</dd>'
            f'<dt>置信度</dt><dd>{shot["confidence"]:.2f}</dd></dl><h3>画面文字</h3><ul>{text_rows}</ul></div></div>'
            f'<aside class="gate-one-decision {escape(selection["status"], quote=True)}"><h3>选择结论</h3><dl>'
            f'<dt>状态</dt><dd>{escape(selection["status"])}</dd>'
            f'<dt>adopted</dt><dd>{adopted}</dd>'
            f'<dt>下游资格</dt><dd><code>eligible_for_downstream={downstream}</code></dd>'
            f'<dt>拒绝原因</dt><dd>{escape(reason_text)}</dd></dl>'
            + ('<p class="risk">确认其他商品：该精确镜头禁止下游使用。</p>' if identity["status"] == "other" else '')
            + '</aside></article>'
        )
    action_options = "".join(
        f'<option value="{escape(value, quote=True)}">{escape(value)}</option>'
        for value in sorted({shot["action_phase"] for shot in shots})
    )
    body_options = "".join(
        f'<option value="{escape(value, quote=True)}">{escape(value)}</option>'
        for value in sorted({str(shot["body_part"] or "unmarked") for shot in shots})
    )
    exception_rows = "".join(
        f'<li><code>{escape(shot["shot_id"])}</code> · {escape(shot["source_file"])} · '
        f'{escape(selections[shot["shot_id"]]["status"])} · '
        f'{escape(", ".join(shot["risk_labels"] + selections[shot["shot_id"]]["rejection_reasons"]) or "无异常")}</li>'
        for shot in shots if shot["risk_labels"] or selections[shot["shot_id"]]["status"] != "adopted"
    ) or '<li>无异常镜头。</li>'
    return (
        '<section class="materials-review" data-gate-one-workbench>'
        '<h2>Gate 1 V3 素材与镜头审核</h2>'
        '<div class="gate-one-modebar" role="group" aria-label="Gate 1 审核视图">'
        '<button type="button" class="active" aria-pressed="true" data-review-mode-button="assets">素材库视图</button>'
        '<button type="button" aria-pressed="false" data-review-mode-button="shots">镜头视图</button>'
        '<button type="button" aria-pressed="false" data-review-mode-button="exceptions">异常与审批</button></div>'
        '<section data-review-mode="assets"><div class="gate-one-three-pane">'
        f'<div class="gate-one-queue">{"".join(asset_rows)}</div>'
        f'<div class="gate-one-asset-panels">{"".join(asset_panels)}</div></div></section>'
        '<section data-review-mode="shots" hidden><div class="gate-one-filters">'
        '<input type="search" aria-label="搜索镜头" data-shot-search placeholder="搜索文件、镜头、动作、部位、文字或风险">'
        '<button type="button" class="active" aria-pressed="true" data-shot-filter="all">全部</button>'
        '<button type="button" aria-pressed="false" data-shot-filter="wrong_product">商品错误</button>'
        '<button type="button" aria-pressed="false" data-shot-filter="ambiguous">身份不确定</button>'
        '<button type="button" aria-pressed="false" data-shot-filter="embedded_text">原字幕/促销/水印</button>'
        '<button type="button" aria-pressed="false" data-shot-filter="bad_packshot">Packshot 不合格</button>'
        f'<select aria-label="动作筛选" data-action-filter><option value="all">全部动作</option>{action_options}</select>'
        f'<select aria-label="部位筛选" data-body-filter><option value="all">全部部位</option>{body_options}</select>'
        '<select aria-label="状态筛选" data-status-filter><option value="all">全部状态</option>'
        '<option value="pending_review">待审核</option><option value="adopted">已采用</option>'
        '<option value="ineligible">不可采用</option></select></div><div class="gate-one-three-pane">'
        f'<div class="gate-one-queue">{"".join(shot_rows)}</div>'
        f'<div class="gate-one-shot-panels">{"".join(shot_panels)}</div></div></section>'
        f'<section data-review-mode="exceptions" hidden><p>审批命令和 checkpoint 状态继续由页面右侧的固定 Gate 区承载。</p><ul>{exception_rows}</ul></section>'
        '</section>'
    )


def _gate_two_copy(job_dir: Path) -> str:
    proposal = _json_object(_job_path(job_dir, "artifacts/02_proposal/proposal.json"))
    script = _json_object(_job_path(job_dir, "artifacts/03_script/script.json"))
    ledger = _json_object(_job_path(job_dir, "artifacts/03_script/fact_ledger.json")) or {}
    violations = _json_object(_job_path(job_dir, "artifacts/03_script/script_violation_report.json")) or {}
    if proposal is None or script is None:
        return '<section class="copy-review"><h2>Proposal 与完整脚本</h2><p class="material-empty">正式 Proposal 或脚本尚不可用。</p></section>'
    claims = proposal.get("claims") if isinstance(proposal.get("claims"), list) else []
    proposal_rows = "".join(f"<li>{escape(str(value))}</li>" for value in claims)
    fact_refs = ", ".join(str(value) for value in proposal.get("fact_refs", []) if isinstance(value, str)) or "—"
    visuals = "; ".join(f'{item.get("category", "—")} × {item.get("minimum", "—")}' for item in proposal.get("required_visuals", []) if isinstance(item, dict)) or "—"
    locks = "; ".join(f"{key}={value}" for key, value in sorted(proposal.get("runtime_locks", {}).items())) if isinstance(proposal.get("runtime_locks"), dict) else "—"
    script_rows = []
    for segment in script.get("segments", []) if isinstance(script.get("segments"), list) else []:
        if not isinstance(segment, dict):
            continue
        facts = ", ".join(str(item) for item in segment.get("fact_refs", []) if isinstance(item, str)) or "—"
        script_rows.append(
            f'<article class="script-segment"><h3>{escape(str(segment.get("segment_id", "—")))} · {escape(str(segment.get("role", "—")))}</h3>'
            f'<p>{escape(str(segment.get("text", "—")))}</p><dl><dt>素材类别</dt><dd>{escape(str(segment.get("material_category", "—")))}</dd><dt>时长</dt><dd>{escape(str(segment.get("target_duration_us", "—")))}</dd><dt>高亮</dt><dd>{escape(str(segment.get("highlight_text", "—")))}</dd>'
            f'<dt>事实绑定</dt><dd>{escape(facts)}</dd><dt>授权类型</dt><dd>{escape(str(segment.get("authorization_type", "历史脚本未标记")))}</dd><dt>视觉要求</dt><dd>{escape(str(segment.get("visual_requirement", "—")))}</dd></dl></article>'
        )
    script_html = "".join(script_rows) or '<p class="material-empty">无脚本分段。</p>'
    return (
        '<section class="copy-review"><h2>Proposal</h2>'
        f'<dl><dt>语言</dt><dd>{escape(str(proposal.get("language", "—")))}</dd><dt>目标时长</dt><dd>{escape(str(proposal.get("target_duration_us", "—")))} µs</dd><dt>CTA</dt><dd>{escape(str(proposal.get("cta", "—")))}</dd><dt>事实引用</dt><dd>{escape(fact_refs)}</dd><dt>必需视觉</dt><dd>{escape(visuals)}</dd><dt>运行时锁</dt><dd>{escape(locks)}</dd></dl>'
        f'<h3>获准主张</h3><ul>{proposal_rows or "<li>无</li>"}</ul><h2>完整脚本</h2><dl><dt>模板</dt><dd>{escape(str(script.get("template", "—")))}</dd><dt>模板理由</dt><dd>{escape(str(script.get("template_reason", "—")))}</dd><dt>已批准</dt><dd>{escape(str(script.get("approved", "—")))}</dd><dt>目标时长</dt><dd>{escape(str(script.get("target_duration_us", "—")))}</dd></dl>'
        f'<h3>Gate 2-B 人工审核项</h3><ul><li>Hook 强度</li><li>痛点具体性</li><li>Product/Demo 事实支持</li><li>CTA 转化力度</li><li>目标时长与口播节奏</li><li>素材支持</li></ul>'
        f'<p><strong>Fact ledger：</strong>{escape(str(len(ledger.get("entries", []))))} 条。<strong>违规报告：</strong>{escape(str(violations.get("status", "未生成")))}。</p><h3>逐段</h3>{script_html}</section>'
    )


def _gate_three_scene_plan(job_dir: Path, media_prefix: str) -> str:
    plan = _json_object(_job_path(job_dir, "artifacts/04_scene_plan/scene_plan.json"))
    materials = _json_object(_job_path(job_dir, "artifacts/01_research/materials.json")) or {}
    script = _json_object(_job_path(job_dir, "artifacts/03_script/script.json")) or {}
    if plan is None or not isinstance(plan.get("scenes"), list):
        return '<section class="scene-review"><h2>脚本与镜头审核</h2><p class="material-empty">Scene Plan 尚不可用。</p></section>'
    candidates = {item.get("candidate_id"): item for item in materials.get("candidates", []) if isinstance(item, dict)}
    scenes_by_segment = {}
    for scene in plan["scenes"]:
        if not isinstance(scene, dict):
            continue
        scenes_by_segment.setdefault(scene.get("segment_id"), []).append(scene)

    def scene_pair(scene):
        scene_id = str(scene.get("scene_id", "—"))
        timeline = scene.get("timeline_range") if isinstance(scene.get("timeline_range"), dict) else {}
        start, end = timeline.get("start_us", 0), timeline.get("end_us", 0)
        seconds = f"{int(start) / 1_000_000:.1f}–{int(end) / 1_000_000:.1f}s" if isinstance(start, int) and isinstance(end, int) else "—"
        candidate = candidates.get(scene.get("candidate_id"), {})
        preview_url = ""
        contact_sheet = candidate.get("contact_sheet") if isinstance(candidate, dict) else None
        try:
            preview = _job_path(job_dir, contact_sheet)
            preview_url = media_prefix + quote(str(contact_sheet), safe="/") if preview.is_file() else ""
        except ValueError:
            pass
        preview = f'<img loading="lazy" src="{escape(preview_url, quote=True)}" alt="{escape(scene_id, quote=True)} 素材预览">' if preview_url else '<div class="material-empty">素材预览不可用</div>'
        source = scene.get("source_range") if isinstance(scene.get("source_range"), dict) else {}
        transition = scene.get("transition") if isinstance(scene.get("transition"), dict) else {}
        anchor = scene.get("sound_anchor") if isinstance(scene.get("sound_anchor"), dict) else {}
        facts = ", ".join(str(item) for item in scene.get("fact_refs", []) if isinstance(item, str)) or "—"
        keyframes = "; ".join(f"{item.get('property', '—')}@{item.get('at_us', '—')}={item.get('value', '—')}" for item in scene.get("keyframes", []) if isinstance(item, dict)) or "—"
        effects = "; ".join(f"{item.get('name', '—')} · {item.get('purpose', '—')}" for item in scene.get("effects", []) if isinstance(item, dict)) or "—"
        stickers = "; ".join(f"{item.get('text', '—')}@{item.get('at_us', '—')}/{item.get('duration_us', '—')}" for item in scene.get("stickers", []) if isinstance(item, dict)) or "—"
        delivery = scene.get("voice_delivery") if isinstance(scene.get("voice_delivery"), dict) else {}
        risks = ", ".join(str(item) for item in scene.get("compliance_risks", []) if isinstance(item, str)) or "—"
        return (
            f'<article class="scene-pair" id="{escape(scene_id, quote=True)}">'
            f'<div class="scene-visual"><div class="scene-title"><h3>{escape(scene_id)}</h3><strong>{escape(seconds)}</strong></div>'
            f'{preview}<p>{escape(str(scene.get("visible_action", "—")))}</p><code>{escape(str(scene.get("candidate_id", "—")))} · {escape(str(scene.get("source_id", "—")))}</code>'
            f'<small>{escape(str(candidate.get("source_file", "—")))}</small></div>'
            f'<div class="scene-audit"><h3>{escape(scene_id)} 附加内容</h3><dl>'
            f'<dt>事实绑定</dt><dd class="fact-field">{escape(facts)}</dd><dt>前接</dt><dd>{escape(str(transition.get("in", "—")))}</dd><dt>后接</dt><dd>{escape(str(transition.get("out", "—")))}</dd>'
            f'<dt>时间区间</dt><dd>{escape(seconds)} · 源 {escape(str(source.get("start_us", "—")))}–{escape(str(source.get("end_us", "—")))} µs</dd>'
            f'<dt>声音锚点</dt><dd class="sound-field">{escape(str(anchor.get("kind", "声音")))} · {escape(str(anchor.get("cue", "—")))} · {escape(str(anchor.get("at_us", "—")))}</dd>'
            f'<dt>情绪节奏</dt><dd class="rhythm-field">{escape(str(scene.get("emotional_rhythm", "—")))}</dd>'
            f'<dt>关键帧</dt><dd>{escape(keyframes)}</dd><dt>特效</dt><dd>{escape(effects)}</dd><dt>贴纸</dt><dd>{escape(stickers)}</dd>'
            f'<dt>口播方式</dt><dd>{escape(str(delivery.get("pace", "—")))} / {escape(str(delivery.get("emotion", "—")))} / {escape(str(delivery.get("emphasis", "—")))}</dd>'
            f'<dt>合规风险</dt><dd class="risk-field">{escape(risks)}</dd></dl></div></article>'
        )

    rows = []
    segments = [item for item in script.get("segments", []) if isinstance(item, dict)]
    for index, segment in enumerate(segments, 1):
        segment_id = str(segment.get("segment_id", "—"))
        pairs = "".join(scene_pair(scene) for scene in scenes_by_segment.get(segment_id, [])) or '<p class="material-empty">该脚本项没有对应镜头。</p>'
        segment_duration = segment.get("target_duration_us")
        duration_text = f"{segment_duration / 1_000_000:.1f}s" if isinstance(segment_duration, int) else "—"
        facts = ", ".join(str(item) for item in segment.get("fact_refs", []) if isinstance(item, str)) or "—"
        rows.append(
            f'<article class="scene-review-row"><div class="segment-role"><strong>{index:02d}</strong><h3>{escape(str(segment.get("role", "—")))}</h3><code>{escape(segment_id)}</code><p>{escape(duration_text)}</p></div>'
            f'<div class="segment-copy"><span>口播</span><p>{escape(str(segment.get("text", "—")))}</p><dl><dt>高亮</dt><dd>{escape(str(segment.get("highlight_text", "—")))}</dd><dt>事实</dt><dd>{escape(facts)}</dd><dt>视觉要求</dt><dd>{escape(str(segment.get("visual_requirement", "—")))}</dd></dl></div>'
            f'<div class="scene-pairs">{pairs}</div></article>'
        )
    duration = plan.get("target_duration_us")
    duration_text = f"{duration / 1_000_000:.1f} 秒" if isinstance(duration, int) else "—"
    return (
        f'<section class="scene-review"><div class="scene-review-summary"><h2>脚本与镜头审核矩阵 · {escape(duration_text)}</h2>'
        f'<p>{len(segments)} 个脚本项 · {sum(len(items) for items in scenes_by_segment.values())} 个镜头 · 按成片时间顺序完整展示</p></div>'
        '<div class="scene-review-head"><strong>脚本项</strong><strong>口播</strong><strong>视频素材展示</strong><strong>其他附加内容</strong></div>'
        f'{"".join(rows) or "<p class=\"material-empty\">无分镜。</p>"}</section>'
    )


def _gate_three_formal_package(job_dir: Path, media_prefix: str) -> str:
    variants = _json_object(_job_path(job_dir, "artifacts/04_scene_plan/variant_scene_plans.json"))
    intents = _json_object(_job_path(job_dir, "artifacts/04_scene_plan/creative_intent.json"))
    reuse = _json_object(_job_path(job_dir, "artifacts/04_scene_plan/reuse_report.json"))
    feedback = _json_object(_job_path(job_dir, "artifacts/04_scene_plan/skill1_feedback.json"))
    if not all((variants, intents, reuse, feedback)):
        return ""
    intent_map = {
        (item.get("variant_id"), item.get("scene_id"), item.get("beat_id")): item
        for item in intents.get("intents", []) if isinstance(item, dict)
    }
    cards, scene_count, complete_count = [], 0, 0
    for variant in variants.get("variants", []):
        if not isinstance(variant, dict):
            continue
        variant_id = str(variant.get("variant_id", "—"))
        rows = []
        for scene in variant.get("scenes", []):
            if not isinstance(scene, dict):
                continue
            scene_count += 1
            key = (variant_id, scene.get("scene_id"), scene.get("beat_id"))
            intent = intent_map.get(key, {})
            if all(name in intent for name in ("motion", "caption", "sticker", "effect", "sfx", "transition")):
                complete_count += 1
            primary = scene.get("primary", {}) if isinstance(scene.get("primary"), dict) else {}
            review = primary.get("visual_review", {}) if isinstance(primary.get("visual_review"), dict) else {}
            speed = primary.get("speed", {}) if isinstance(primary.get("speed"), dict) else {}
            backups = scene.get("backups", []) if isinstance(scene.get("backups"), list) else []
            backup_text = ", ".join(str(item.get("candidate_id", "—")) for item in backups if isinstance(item, dict)) or "缺失"
            backup_review = "".join(
                f'<li>{escape(str(item.get("candidate_id", "—")))} / {escape(str(item.get("source_id", "—")))} · {escape(str(item.get("source_range", {})))} · {escape(str(item.get("visual_review", {}).get("status", "—")))}</li>'
                for item in backups if isinstance(item, dict)
            ) or "<li>缺失</li>"
            preview_media = []
            for label, relative in review.get("previews", {}).items():
                try:
                    path = _job_path(job_dir, relative)
                except ValueError:
                    path = None
                if path is None or not path.is_file():
                    preview_media.append(f'<span class="material-empty">{escape(str(label))}：不可用</span>')
                    continue
                url = escape(media_prefix + quote(relative, safe="/"), quote=True)
                preview_media.append(
                    f'<video controls preload="none" src="{url}"></video>'
                    if str(relative).lower().endswith((".mp4", ".mov", ".webm"))
                    else f'<img loading="lazy" src="{url}" alt="{escape(str(label), quote=True)}">'
                )
            preview_html = '<p><strong>首/中/尾帧与短视频预览</strong></p><div class="formal-preview-grid">' + "".join(preview_media) + "</div>"
            rows.append(
                f'<article class="script-segment"><h3>{escape(str(scene.get("scene_id", "—")))} · {escape(str(scene.get("beat_id", "—")))}</h3>'
                f'<p><strong>口播：</strong>{escape(str(scene.get("spoken_phrase", "—")))}</p>{preview_html}<dl>'
                f'<dt>主镜头</dt><dd>{escape(str(primary.get("candidate_id", "—")))} / {escape(str(primary.get("source_id", "—")))}</dd>'
                f'<dt>源区间</dt><dd>{escape(str(primary.get("source_range", {})))}</dd><dt>备用镜头</dt><dd>{escape(backup_text)}</dd><dt>备用镜头复核</dt><dd><ul>{backup_review}</ul></dd><dt>匹配理由</dt><dd>{escape(str(primary.get("match_reason", "—")))}</dd>'
                f'<dt>精确复核</dt><dd>{escape(str(review.get("status", "—")))}</dd><dt>实际动作 / 身体部位</dt><dd>{escape(str(review.get("actual_actions", [])))} / {escape(str(review.get("body_parts", [])))}</dd><dt>商品身份 / 品牌品名可读</dt><dd>{escape(str(review.get("product_identity", "—")))} / {escape(str(review.get("brand_readable", "—")))} / {escape(str(review.get("product_name_readable", "—")))}</dd><dt>景别 / 角度 / 构图</dt><dd>{escape(str(review.get("shot_scale", "—")))} / {escape(str(review.get("angle", "—")))} / {escape(str(review.get("composition", "—")))}</dd><dt>边界准确</dt><dd>{escape(str(review.get("boundary_accurate", "—")))}</dd><dt>字幕水印与风险</dt><dd>{escape(str(review.get("overlays", {})))} / {escape(str(review.get("risks", [])))}</dd>'
                f'<dt>播放速度</dt><dd>{escape(str(speed.get("rate", "—")))} · {escape(str(speed.get("reason", "—")))}</dd>'
                f'<dt>镜头运动意图</dt><dd>{escape(str(intent.get("motion", {})))}</dd><dt>字幕强调意图</dt><dd>{escape(str(intent.get("caption", {})))}</dd>'
                f'<dt>贴纸意图</dt><dd>{escape(str(intent.get("sticker", {})))}</dd><dt>动态特效意图</dt><dd>{escape(str(intent.get("effect", {})))}</dd>'
                f'<dt>SFX 意图</dt><dd>{escape(str(intent.get("sfx", {})))}</dd><dt>转场意图</dt><dd>{escape(str(intent.get("transition", {})))}</dd></dl></article>'
            )
        cards.append(f'<section class="script-segment"><h2>{escape(variant_id)}</h2>{"".join(rows)}</section>')
    beats = variants.get("semantic_beats", []) if isinstance(variants.get("semantic_beats"), list) else []
    beat_rows = "".join(f'<li>{escape(str(item.get("beat_id", "—")))} · {escape(str(item.get("spoken_phrase", "—")))} · {escape(str(item.get("narrative_task", "—")))}</li>' for item in beats if isinstance(item, dict))
    feedback_items = feedback.get("items", []) if isinstance(feedback.get("items"), list) else []
    feedback_text = "无反馈项" if not feedback_items else escape(str(feedback_items))
    completeness = f"{complete_count}/{scene_count} 完整" if scene_count else "0/0"
    return (
        '<section class="scene-review"><h2>多视频独立视觉路线</h2>'
        f'<p>共 {escape(str(variants.get("variant_count", 0)))} 条视频。</p><h3>语义节拍</h3><ul>{beat_rows}</ul>{"".join(cards)}'
        '<h2>复用报告</h2><dl>'
        f'<dt>精确区间复用</dt><dd>{escape(str(reuse.get("exact_range_reuse_count", "—")))}</dd><dt>唯一候选</dt><dd>{escape(str(reuse.get("unique_candidate_count", "—")))}</dd><dt>唯一来源</dt><dd>{escape(str(reuse.get("unique_source_count", "—")))}</dd></dl>'
        f'<h2>Skill 1 分类反馈</h2><p>{feedback_text}</p><h2>Skill 4 交接完整性</h2><p>{escape(completeness)}</p></section>'
    )


def _gate_four_audio(job_dir: Path, media_prefix: str) -> str:
    plan = _json_object(_job_path(job_dir, "artifacts/05_assets_audio/audio_plan.json"))
    timings = _json_object(_job_path(job_dir, "artifacts/05_assets_audio/timings.json"))
    if plan is None or timings is None:
        return '<section class="audio-review"><h2>音频审核</h2><p class="material-empty">Audio Plan 尚不可用。</p></section>'
    assets = [item for item in plan.get("assets", []) if isinstance(item, dict)]
    by_kind = {}
    for asset in assets:
        by_kind.setdefault(asset.get("kind"), []).append(asset)

    def player(asset):
        relative = asset.get("file")
        try:
            path = _job_path(job_dir, relative)
        except ValueError:
            return '<span class="risk">资产路径无效</span>'
        if not path.is_file():
            return '<span class="risk">资产缺失</span>'
        url = escape(media_prefix + quote(relative, safe="/"), quote=True)
        return f'<audio controls preload="none" src="{url}"></audio>'

    voice = by_kind.get("voice", [{}])[0]
    tts = plan.get("tts") if isinstance(plan.get("tts"), dict) else {}
    segment_assets = {item.get("segment_id"): item for item in by_kind.get("voice_segment", [])}
    segments = [item for item in timings.get("segments", []) if isinstance(item, dict)]
    segment_rows, buttons = [], []
    for index, item in enumerate(segments):
        segment_id = str(item.get("segment_id", "—"))
        start_us, end_us = item.get("start_us", 0), item.get("end_us", 0)
        buttons.append(f'<button type="button" data-audio-target="audio-{escape(segment_id, quote=True)}">{start_us / 1_000_000:.2f}–{end_us / 1_000_000:.2f}s</button>')
        asset = segment_assets.get(segment_id, {})
        pause_us = (
            segments[index + 1].get("start_us", end_us) - end_us
            if index < len(segments) - 1 else 0
        )
        segment_rows.append(
            f'<article class="script-segment" id="audio-{escape(segment_id, quote=True)}"><h3>{escape(segment_id)}</h3><p>{escape(str(item.get("text", "—")))}</p>{player(asset)}<dl>'
            f'<dt>区间</dt><dd>{escape(str(start_us))}–{escape(str(end_us))} µs</dd><dt>停顿</dt><dd>{escape(str(pause_us))} µs</dd>'
            f'<dt>响度 / 峰值</dt><dd>{escape(str(asset.get("loudness_lufs", "—")))} LUFS / {escape(str(asset.get("true_peak_db", "—")))} dB</dd></dl></article>'
        )
    music_rows = []
    for asset in by_kind.get("music", []):
        music_rows.append(
            f'<article class="script-segment"><h3>{escape(str(asset.get("title", asset.get("asset_id", "—"))))}</h3>{player(asset)}<dl><dt>作者</dt><dd>{escape(str(asset.get("author", "—")))}</dd>'
            f'<dt>许可证</dt><dd>{escape(str(asset.get("license", "—")))} · {escape(str(asset.get("license_url", "—")))}</dd><dt>署名</dt><dd>{escape(str(asset.get("attribution", "—")))}</dd>'
            f'<dt>来源</dt><dd>{escape(str(asset.get("source_page", "—")))}</dd><dt>响度 / 峰值</dt><dd>{escape(str(asset.get("loudness_lufs", "—")))} LUFS / {escape(str(asset.get("true_peak_db", "—")))} dB</dd></dl></article>'
        )
    caption_asset = by_kind.get("caption", [{}])[0]
    try:
        captions = _job_path(job_dir, caption_asset.get("file")).read_text(encoding="utf-8")
    except (OSError, TypeError, ValueError, UnicodeError):
        captions = "字幕不可用"
    sfx_rows = "".join(f'<li>{escape(str(item.get("asset_id", "—")))} · {escape(str(item.get("duration_us", "—")))} µs</li>' for item in by_kind.get("sfx", [])) or "<li>无 SFX</li>"
    music_html = "".join(music_rows) or '<p class="material-empty">无音乐，Voice-only。</p>'
    return (
        '<section class="audio-review"><h2>完整口播与锁定配置</h2>'
        f'{player(voice)}<dl><dt>模型 / 音色</dt><dd>{escape(str(tts.get("model", "—")))} / {escape(str(tts.get("voice", "—")))}</dd><dt>语言 / 语速</dt><dd>{escape(str(tts.get("language", "—")))} / {escape(str(tts.get("speed", "—")))}</dd><dt>响度 / 峰值</dt><dd>{escape(str(voice.get("loudness_lufs", "—")))} LUFS / {escape(str(voice.get("true_peak_db", "—")))} dB</dd></dl>'
        f'<h2>可点击时间轴与逐段试听</h2><div class="scene-timeline">{"".join(buttons)}</div>{"".join(segment_rows)}'
        f'<h2>音乐候选与授权</h2>{music_html}<h2>SFX</h2><ul>{sfx_rows}</ul><h2>字幕</h2><pre>{escape(captions)}</pre>'
        '<h2>审批摘要</h2><p>请试听完整口播与逐段停顿，核对商品名/成分发音、带货节奏、字幕时间、音乐匹配及许可证后再批准。</p>'
        '<script>(function(){document.querySelectorAll("[data-audio-target]").forEach(function(button){button.addEventListener("click",function(){var target=document.getElementById(button.dataset.audioTarget),audio=target&&target.querySelector("audio");if(audio){audio.currentTime=0;var playback=audio.play();if(playback&&playback.catch)playback.catch(function(){})}})})})()</script></section>'
    )


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, allow_nan=False,
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _transition_review_section(
    job_dir: Path, media_prefix: str, packaging: dict,
    report_selected: dict,
) -> str | None:
    schema_root = Path(__file__).parents[1] / "schemas"
    schema = _json_object(schema_root / "hyperframes-verification.schema.json")
    observations_schema = _json_object(schema_root / "transition-observations.schema.json")
    transition = packaging.get("transition_motion")
    review = report_selected.get("transition_review")
    report_preview = report_selected.get("hyperframes_preview")
    report_verification = report_selected.get("hyperframes_verification")
    selected_id = packaging.get("selected_variant_id")
    if not all(isinstance(item, dict) for item in (
        schema, transition, review, report_preview, report_verification,
    )):
        return None
    try:
        preview_relative = report_preview["path"]
        verification_relative = report_verification["path"]
        observations_relative = transition["observations_path"]
        if (
            transition["state"] != "portable_verified"
            or review["status"] != "awaiting_content_review"
            or preview_relative != f"renders/variants/{selected_id}/hyperframes/preview.mp4"
            or verification_relative != f"renders/variants/{selected_id}/hyperframes/verification.json"
            or observations_relative
            != "artifacts/07_compose/transition_observations.json"
        ):
            return None
        preview_path = _job_path(job_dir, preview_relative)
        verification_path = _job_path(job_dir, verification_relative)
        observations_path = _job_path(job_dir, observations_relative)
        verification = _json_object(verification_path)
        observations = _json_object(observations_path)
        if (
            verification is None or not _schema_ok(verification, schema)
            or observations is None
            or not _schema_ok(observations, observations_schema)
            or not preview_path.is_file()
            or review_sha256(preview_path) != report_preview["sha256"]
            or review_sha256(verification_path) != report_verification["sha256"]
            or review_sha256(observations_path) != transition["observations_sha256"]
            or verification["render"]["sha256"] != report_preview["sha256"]
            or verification["layers"]
            != ["caption_motion", "dynamic_packaging", "transition_motion"]
            or verification["rendered_layers"]
            != ["caption_motion", "dynamic_packaging", "transition_motion"]
            or verification["capabilities"]["transition_motion"] != "portable_verified"
            or verification["input_sha256"]["packaging_plan"]
            != packaging["packaging_plan_sha256"]
            or verification["input_sha256"]["transition_catalog"]
            != transition["catalog_sha256"]
            or verification["input_sha256"]["transition_observations"]
            != transition["observations_sha256"]
        ):
            return None
        decisions = [
            item for item in transition["decisions"]
            if item["variant_id"] == selected_id
        ]
        observations_by_key = {}
        for observation in observations["observations"]:
            key = (observation["variant_id"], observation["anchor_id"])
            if key in observations_by_key:
                return None
            observations_by_key[key] = observation
        selected_observation_keys = {
            key for key in observations_by_key if key[0] == selected_id
        }
        selected_decision_keys = {
            (selected_id, item["anchor_id"]) for item in decisions
        }
        if selected_observation_keys != selected_decision_keys:
            return None
        decision_sha256 = _canonical_sha256(decisions)
        if (
            review["decision_sha256"] != decision_sha256
            or verification["input_sha256"]["transition_decisions"] != decision_sha256
        ):
            return None
        items = review["items"]
        if [item["transition_id"] for item in items] != [
            item["transition_id"] for item in decisions
        ]:
            return None
        cards = []
        for item, decision in zip(items, decisions):
            observation = observations_by_key.get((selected_id, decision["anchor_id"]))
            if (
                observation is None
                or item["handles"] != observation["handles"]
                or any(
                    observation[key] != decision[key]
                    for key in ("event_type", "source_segment_ids", "anchor_us", "safety")
                )
            ):
                return None
            for key in (
                "transition_id", "anchor_id", "preset_id", "state", "reason",
                "score", "seed", "safety", "sfx_cue",
            ):
                if item[key] != decision[key]:
                    return None
            frame_html = []
            if decision["render_mode"] == "hard_cut":
                if item["frames"] != [] or item["state"] not in ("hard_cut", "cancelled"):
                    return None
                frame_html.append('<p class="material-empty">硬切，无需动画帧</p>')
            else:
                if item["state"] not in ("selected", "downgraded"):
                    return None
                for role in ("start", "peak", "end"):
                    frame = item["frames"][role]
                    expected = (
                        f"reviews/gate_05/transitions/{selected_id}/"
                        f"{decision['transition_id']}-{role}.png"
                    )
                    if frame["path"] != expected:
                        return None
                    path = _job_path(job_dir, expected)
                    if not path.is_file() or review_sha256(path) != frame["sha256"]:
                        return None
                    url = escape(media_prefix + quote(expected, safe="/"), quote=True)
                    frame_html.append(
                        f'<figure><figcaption>{role}</figcaption><img loading="lazy" '
                        f'src="{url}" alt="{escape(decision["transition_id"], quote=True)} {role}"></figure>'
                    )
            score = item["score"]
            handles = item["handles"]
            safety = item["safety"]
            visual = observation["visual_relation"]
            timing = observation["timing_relation"]
            cards.append(
                '<article class="transition-decision"><dl>'
                f'<dt>事件 / 源镜头</dt><dd>{escape(observation["event_type"])} / {escape(", ".join(observation["source_segment_ids"]))}</dd>'
                f'<dt>语义关系</dt><dd>{escape(observation["semantic_relation"])}</dd>'
                f'<dt>主体 / 运动方向</dt><dd>{escape(visual["subject_relation"])} / {escape(visual["motion_direction"])}</dd>'
                f'<dt>镜别 / 亮度</dt><dd>{escape(visual["shot_scale_change"])} / {escape(visual["brightness_change"])}</dd>'
                f'<dt>时序关系</dt><dd>speech_boundary={str(timing["speech_boundary"]).lower()} / beat_strength={escape(timing["beat_strength"])}</dd>'
                f'<dt>决策方向 / 强度</dt><dd>{escape(decision["direction"])} / {escape(decision["intensity"])}</dd>'
                f'<dt>预设 / 状态</dt><dd>{escape(item["preset_id"])} / {escape(item["state"])}</dd>'
                f'<dt>选择原因</dt><dd>{escape(item["reason"])}</dd>'
                f'<dt>匹配分</dt><dd>total {escape(str(score.get("total", "—")))} / best {escape(str(score.get("best", "—")))}</dd>'
                f'<dt>seed</dt><dd>{item["seed"]}</dd>'
                f'<dt>句柄</dt><dd>outgoing {handles["outgoing_tail_us"]} µs / incoming {handles["incoming_head_us"]} µs</dd>'
                f'<dt>安全</dt><dd>critical_event={str(safety["critical_event"]).lower()} / occupied={len(safety["occupied_regions"])}</dd>'
                f'<dt>SFX planner cue</dt><dd>{escape(item["sfx_cue"])} · '
                '实际生成／授权／混音状态见音效 A/B 听审</dd>'
                f'</dl><div class="transition-frames">{"".join(frame_html)}</div></article>'
            )
        return (
            '<section class="transition-review"><h3>开场与镜头转场</h3>'
            '<p>仅展示已持久化的选中变体证据；工程通过不等于内容通过。</p>'
            f'{"".join(cards) or "<p class=\"material-empty\">本版仅保留硬切，无需抽取转场帧。</p>"}</section>'
        )
    except (KeyError, TypeError, ValueError, OSError):
        return None


def _gate_five_comparison(job_dir: Path, media_prefix: str) -> str:
    from .caption_motion import PRESET_NAMES_ZH, load_caption_catalog
    from .compose import verify_sfx_render_evidence
    from .sfx_packaging import load_sfx_catalog

    schema_root = Path(__file__).parents[1] / "schemas"
    packaging_schema = _json_object(schema_root / "packaging.schema.json")
    report_schema = _json_object(schema_root / "render-report.schema.json")

    report = _json_object(_job_path(job_dir, "artifacts/07_compose/render_report.json"))
    variants = report.get("variants") if report is not None else None
    valid_variants = [
        item for item in variants
        if isinstance(item, dict)
        and re.fullmatch(r"version_[0-9]{3}", item.get("variant_id", ""))
    ] if isinstance(variants, list) else []
    if not valid_variants:
        return ('<section class="packaging-comparison"><h2>当前版 vs 动态包装版</h2>'
                '<p class="risk">渲染报告证据缺失或畸形，需要人工复核。'
                '转场证据缺失或身份不一致，需要人工复核。</p></section>')
    packaging = _json_object(_job_path(job_dir, "artifacts/07_compose/packaging.json"))
    identity_risk = (
        '<section class="packaging-comparison"><h2>当前版 vs 动态包装版</h2>'
        '<p class="risk">正式证据身份不一致；转场证据缺失或身份不一致，需要人工复核。</p></section>'
    )
    if (
        packaging is None or packaging_schema is None or report_schema is None
        or not _schema_ok(packaging, packaging_schema)
        or not _schema_ok(report, report_schema)
    ):
        return identity_risk
    selected_id = packaging["selected_variant_id"]
    sfx = packaging.get("sfx_packaging")
    sfx_evidence = report.get("sfx_evidence")
    sfx_html = ""
    if sfx is not None or sfx_evidence is not None:
        try:
            verify_sfx_render_evidence(job_dir, packaging, report)
            catalog = {
                item["asset_id"]: item for item in load_sfx_catalog()["assets"]
            }
            sfx_decisions = [
                item for item in sfx["decisions"]
                if item.get("variant_id") == selected_id
            ]
            selected_sfx = [item for item in sfx_decisions if item["state"] == "selected"]
            for item in selected_sfx:
                asset = catalog[item["asset_id"]]
                raw = _job_path(
                    job_dir,
                    f'artifacts/07_compose/sfx-assets/{item["asset_id"]}.mp3',
                )
                if (
                    item["asset_sha256"] != asset["sha256"]
                    or not raw.is_file()
                    or review_sha256(raw) != asset["sha256"]
                ):
                    raise ValueError
            selected_report = next(
                item for item in valid_variants if item["variant_id"] == selected_id
            )
            baseline = selected_report["preview"]["path"]
            if not selected_sfx:
                sfx_html = (
                    '<section class="sfx-review"><h2>音效 A/B 听审</h2>'
                    '<div class="packaging-videos"><figure><figcaption>无选中音效·保留基线</figcaption>'
                    f'<video controls preload="metadata" src="{escape(media_prefix + quote(baseline, safe="/"), quote=True)}"></video>'
                    '</figure></div><p>无 A/B 成片：本版没有选中音效事件，不生成 SFX stem 或音效预览。</p>'
                    '<p class="risk">manual_review_required · pending</p></section>'
                )
            else:
                packaged = selected_report["sfx_preview"]["path"]
                event_rows = []
                for item in sfx_decisions:
                    at_us = item["at_us"]
                    asset_id = item.get("asset_id")
                    raw_player = ""
                    if item["state"] == "selected":
                        raw_relative = f"artifacts/07_compose/sfx-assets/{asset_id}.mp3"
                        raw_player = (
                            f'<audio controls preload="metadata" src="{escape(media_prefix + quote(raw_relative, safe="/"), quote=True)}"></audio>'
                        )
                    event_rows.append(
                        '<article class="sfx-event"><dl>'
                        f'<dt>cue</dt><dd>{escape(str(item["cue_id"]))}</dd>'
                        f'<dt>文件</dt><dd>{escape(str(asset_id or "—"))}</dd>'
                        f'<dt>落点</dt><dd>{at_us / 1_000_000:.2f}s</dd>'
                        f'<dt>增益</dt><dd>{item["gain_db"]:.1f} dB</dd>'
                        f'<dt>原因</dt><dd>{escape(str(item["reason"]))}</dd>'
                        f'<dt>授权</dt><dd>{escape(str(item.get("license_status") or "—"))}</dd>'
                        f'<dt>状态</dt><dd>{escape(str(item["state"]))} / {escape(str(item["review_status"]))}</dd>'
                        f'</dl>{raw_player}<a href="{escape(media_prefix + quote(packaged, safe="/"), quote=True)}#t={at_us / 1_000_000:.6f}">成片时间点</a></article>'
                    )
                sfx_html = (
                    '<section class="sfx-review"><h2>音效 A/B 听审</h2>'
                    '<div class="packaging-videos">'
                    f'<figure><figcaption>无音效基线</figcaption><video controls preload="metadata" src="{escape(media_prefix + quote(baseline, safe="/"), quote=True)}"></video></figure>'
                    f'<figure><figcaption>音效包装版</figcaption><video controls preload="metadata" src="{escape(media_prefix + quote(packaged, safe="/"), quote=True)}"></video></figure>'
                    '</div><h3>逐事件试听</h3>' + "".join(event_rows)
                    + '<p>自动媒体 QA 和有限声学测量不代替人工听审。</p>'
                    '<p class="risk">manual_review_required · pending</p>'
                    '<p>人工听审检查：同步准确、口播清楚、音量自然、无模板堆砌、无错误情绪或合规误导。</p></section>'
                )
        except (KeyError, StopIteration, TypeError, ValueError):
            sfx_html = (
                '<section class="sfx-review"><h2>音效 A/B 听审</h2>'
                '<p class="risk">SFX 证据缺失或篡改 · manual_review_required</p></section>'
            )
    packaging_variants = packaging["variants"]
    packaging_ids = [item["variant_id"] for item in packaging_variants]
    report_ids = [item["variant_id"] for item in valid_variants]
    expected_input_ref = {
        "ref_type": "artifact", "ref_id": "packaging",
        "revision": packaging["revision"],
    }
    packaging_selected = next(
        (item for item in packaging_variants if item["variant_id"] == selected_id), None,
    )
    report_selected = next(
        (item for item in valid_variants if item["variant_id"] == selected_id), None,
    )
    packaging_hyperframes = (
        packaging_selected.get("hyperframes") if packaging_selected else None
    )
    report_preview = report_selected.get("hyperframes_preview") if report_selected else None
    report_verification = (
        report_selected.get("hyperframes_verification") if report_selected else None
    )
    job_id = _load_job(job_dir)["job_id"]
    if (
        packaging["job_id"] != job_id or report["job_id"] != job_id
        or packaging["revision"] != report["revision"]
        or packaging["run_id"] != report["run_id"]
        or report["input_refs"] != [expected_input_ref]
        or len(packaging_ids) != len(set(packaging_ids))
        or len(report_ids) != len(set(report_ids))
        or set(packaging_ids) != set(report_ids)
        or selected_id not in set(report_ids)
        or not isinstance(packaging_hyperframes, dict)
        or not isinstance(report_preview, dict)
        or not isinstance(report_verification, dict)
        or packaging_hyperframes["preview_path"] != report_preview["path"]
        or packaging_hyperframes["preview_sha256"] != report_preview["sha256"]
        or packaging_hyperframes["verification_path"] != report_verification["path"]
        or packaging_hyperframes["verification_sha256"] != report_verification["sha256"]
    ):
        return identity_risk
    packaging_declares_transition = "transition_motion" in packaging
    report_declares_transition = "transition_review" in report_selected
    if packaging_declares_transition != report_declares_transition:
        return identity_risk
    transition_html = ""
    if packaging_declares_transition:
        transition_html = _transition_review_section(
            job_dir, media_prefix, packaging, report_selected,
        )
        if transition_html is None:
            return identity_risk
    assignments = packaging.get("caption_motion", {}).get("assignments", [])
    dynamic = packaging.get("dynamic_packaging")
    decisions = dynamic.get("decisions") if isinstance(dynamic, dict) else None
    decisions = decisions if isinstance(decisions, list) else []
    by_variant = {
        item.get("variant_id"): item for item in assignments if isinstance(item, dict)
    }
    dynamic_by_variant = {
        variant_id: [
            item for item in decisions
            if isinstance(item, dict) and item.get("variant_id") == variant_id
        ]
        for variant_id in {
            item["variant_id"] for item in valid_variants
        }
    }
    try:
        presets = {item["preset_id"]: item for item in load_caption_catalog()["presets"]}
    except ValueError:
        presets = {}
    cards = []
    for variant in valid_variants:
        variant_id = variant["variant_id"]
        preview = variant.get("preview")
        preview_relative = preview.get("path") if isinstance(preview, dict) else None
        try:
            preview_path = _job_path(job_dir, preview_relative)
        except ValueError:
            preview_path = None
        current_url = (
            escape(media_prefix + quote(preview_relative, safe="/"), quote=True)
            if preview_path is not None and preview_path.is_file() else ""
        )
        current_html = (
            f'<video controls preload="metadata" src="{current_url}"></video>'
            if current_url else '<p class="material-empty">粗剪预览不可用，需要人工复核</p>'
        )
        dynamic_items = dynamic_by_variant.get(variant_id, [])
        dynamic_cards = []
        for decision in dynamic_items:
            target = decision.get("target")
            source = decision.get("source_evidence")
            fallback = decision.get("fallback")
            safety = decision.get("safety")
            target = target if isinstance(target, dict) else {}
            source = source if isinstance(source, dict) else {}
            fallback = fallback if isinstance(fallback, dict) else {}
            safety = safety if isinstance(safety, dict) else {}
            target_label = target.get("target_kind") or "需要人工复核"
            target_id = target.get("target_id") or "需要人工复核"
            event_type = decision.get("event_type") or "需要人工复核"
            effect_id = decision.get("effect_id") or "需要人工复核"
            fact_refs = source.get("fact_refs")
            fact_text = (
                ", ".join(str(item) for item in fact_refs)
                if isinstance(fact_refs, list) and fact_refs else "事实来源缺失"
            )
            authorization = source.get("authorization_type") or "需要人工复核"
            cta_copy = source.get("cta_copy") or "—"
            if event_type == "cta" and source.get("authorization_type") is None:
                cta_copy = f"通用 CTA · {cta_copy}"
            start_us, end_us = decision.get("start_us"), decision.get("end_us")
            timing = (
                f"{start_us / 1_000_000:.2f}–{end_us / 1_000_000:.2f}s"
                if isinstance(start_us, int) and not isinstance(start_us, bool)
                and isinstance(end_us, int) and not isinstance(end_us, bool)
                and 0 <= start_us < end_us else "需要人工复核"
            )
            reasons = fallback.get("reasons")
            fallback_text = (
                ", ".join(str(item) for item in reasons)
                if isinstance(reasons, list) and reasons else "无"
            )
            execution_status = decision.get("execution_status")
            execution = {
                "selected": "已选择", "degraded": "已降级", "cancelled": "已取消",
            }.get(execution_status, "需要人工复核")
            if execution_status is not None:
                execution += f"（{escape(str(execution_status))}）"
            safety_status = safety.get("status")
            safety_text = {
                "passed": "通过", "manual_review_required": "需要人工复核",
                "failed": "失败",
            }.get(safety_status, "需要人工复核")
            if safety_status is not None:
                safety_text += f"（{escape(str(safety_status))}）"
            issues = safety.get("issues")
            issues_text = (
                ", ".join(str(item) for item in issues)
                if isinstance(issues, list) and issues else "无"
            )
            raw_review_status = decision.get("review_status")
            review_status = (
                "待人工审核（pending）" if raw_review_status == "pending"
                else "需要人工复核"
            )
            if raw_review_status not in {None, "pending"}:
                review_status += f"（{escape(str(raw_review_status))}）"
            dynamic_cards.append(
                '<article class="dynamic-decision"><dl>'
                f'<dt>目标 label / id</dt><dd>{escape(str(target_label))} / {escape(str(target_id))}</dd>'
                f'<dt>effect / event_type</dt><dd>{escape(str(effect_id))} / {escape(str(event_type))}</dd>'
                f'<dt>CTA copy</dt><dd>{escape(str(cta_copy))}</dd>'
                f'<dt>fact_refs / authorization</dt><dd>{escape(fact_text)} / {escape(str(authorization))}</dd>'
                f'<dt>时间</dt><dd>{escape(timing)}</dd>'
                f'<dt>fallback 原因</dt><dd>{escape(fallback_text)}</dd>'
                f'<dt>执行</dt><dd>{execution}</dd>'
                f'<dt>安全</dt><dd>{safety_text} · {escape(issues_text)}</dd>'
                f'<dt>审核</dt><dd>{review_status}</dd>'
                '</dl></article>'
            )
        dynamic_html = (
            '<section class="dynamic-packaging-review"><h4>商品强调与 CTA</h4>'
            + "".join(dynamic_cards) + "</section>"
            if dynamic_cards else
            '<section class="dynamic-packaging-review"><h4>商品强调与 CTA</h4>'
            '<p class="material-empty">动态决策证据缺失，需要人工复核</p></section>'
        )
        assignment = by_variant.get(variant_id)
        caption = variant.get("caption_preview")
        caption_relative = caption.get("path") if isinstance(caption, dict) else None
        try:
            caption_path = _job_path(job_dir, caption_relative)
        except ValueError:
            caption_path = None
        packaged = variant.get("hyperframes_preview")
        packaged_relative = packaged.get("path") if isinstance(packaged, dict) else None
        try:
            packaged_path = _job_path(job_dir, packaged_relative)
        except ValueError:
            packaged_path = None
        packaged_html = (
            f'<figure><figcaption>{escape(variant_id)} · 完整包装版</figcaption><video controls preload="metadata" '
            f'src="{escape(media_prefix + quote(packaged_relative, safe="/"), quote=True)}"></video></figure>'
            if packaged_path is not None and packaged_path.is_file()
            else '<figure><figcaption>未选中，不执行完整包装</figcaption></figure>'
        )
        if assignment is not None and caption_path is not None and caption_path.is_file():
            preset = presets.get(assignment.get("preset_id"), {})
            safety = variant.get("caption_safety")
            if not isinstance(safety, dict):
                safety = {
                    "status": "manual_review_required",
                    "sync_status": "manual_review_required",
                    "size_status": "manual_review_required",
                    "safe_area_status": "manual_review_required",
                }
            status_labels = {
                "passed": "通过", "failed": "失败",
                "manual_review_required": "需要人工复核",
                "adjustment_required": "需要调整后重新渲染",
            }
            safe_label = (
                "碰撞失败" if safety.get("safe_area_status") == "failed"
                and "occupied_collision" in safety.get("issues", [])
                else status_labels.get(safety.get("safe_area_status"), "失败")
            )
            try:
                palette = preset["palettes"][int(assignment["palette_id"].split("_")[-1]) - 1]
                palette_text = " / ".join(palette.values())
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                palette_text = assignment.get("palette_id", "—")
            caption_url = escape(media_prefix + quote(caption_relative, safe="/"), quote=True)
            cards.append(
                f'<article class="packaging-pair caption-review-card"><h3>{escape(variant_id)} · '
                f'{escape(PRESET_NAMES_ZH.get(assignment.get("preset_id"), str(assignment.get("preset_id", "—"))))}</h3>'
                '<dl>'
                f'<dt>字体</dt><dd>{escape(str(assignment.get("font_id", "—")))}</dd>'
                f'<dt>色板</dt><dd>{escape(str(palette_text))}</dd>'
                f'<dt>边缘样式</dt><dd>{escape(str(assignment.get("edge_style", "—")))}</dd>'
                f'<dt>字号比例</dt><dd>{escape(str(assignment.get("size_scale", "—")))}</dd>'
                f'<dt>选择理由</dt><dd>{escape(str(assignment.get("selection_reason", "—")))}</dd>'
                f'<dt>字幕同步</dt><dd>{status_labels.get(safety.get("sync_status"), "失败")}</dd>'
                f'<dt>字号范围</dt><dd>{status_labels.get(safety.get("size_status"), "失败")}</dd>'
                f'<dt>主体与安全区</dt><dd>{safe_label}</dd>'
                '</dl><div class="packaging-videos">'
                f'<figure><figcaption>{escape(variant_id)} · 粗剪</figcaption>{current_html}</figure>'
                f'<figure><figcaption>{escape(variant_id)} · 字幕版</figcaption><video controls preload="metadata" src="{caption_url}"></video></figure>'
                f'{packaged_html if packaged_path is not None and packaged_path.is_file() else ""}'
                f'</div>{dynamic_html}</article>'
            )
            continue
        cards.append(
            f'<article class="packaging-pair"><h3>{escape(variant_id)}</h3><div class="packaging-videos">'
            f'<figure><figcaption>{escape(variant_id)} · {"当前版" if packaged_path else "粗剪候选"}</figcaption>'
            f'{current_html}</figure>{packaged_html.replace("完整包装版", "包装版")}'
            f'</div>{dynamic_html}</article>'
        )
    content = transition_html + (
        "".join(cards) or '<p class="material-empty">包装预览尚不可用。</p>'
    )
    return f'<section class="packaging-comparison"><h2>当前版 vs 动态包装版</h2>{content}</section>{sfx_html}'


def _gate_six_status(job_dir: Path) -> str:
    delivery = _json_object(_job_path(job_dir, "artifacts/08_capcut/delivery.json"))
    if delivery is not None:
        music = "已授权 BGM" if delivery.get("music", {}).get("status") == "licensed" else "已明确纯口播"
        relative = delivery.get("final_video", {}).get("path")
        try:
            final_video = _job_path(job_dir, relative)
            video = (
                f'<video controls preload="metadata" src="../../{escape(quote(relative, safe="/"), quote=True)}"></video>'
                if final_video.is_file() else '<p class="risk">成片文件缺失</p>'
            )
        except ValueError:
            video = '<p class="risk">成片路径无效</p>'
        return (
            '<section class="gate-six"><h2>Gate 6 · 最小成片交付</h2>'
            f'<p>选中版本：<code>{escape(str(delivery.get("selected_variant_id", "—")))}</code></p>'
            f'<p>音乐：{music}</p><p>编辑器：未做 CapCut 原生回读（不阻塞本次成片审核）</p>'
            f'{video}</section>'
        )
    preflight = _json_object(_job_path(job_dir, "reviews/gate_06/preflight.json"))
    if preflight is None:
        return '<section class="gate-six"><h2>Gate 6 尚未预检</h2><p class="material-empty">暂无 CapCut GUI 证据。</p></section>'
    handoff = _json_object(_job_path(job_dir, "artifacts/08_capcut/handoff.json")) or {}
    variants = handoff.get("variants") if isinstance(handoff.get("variants"), list) else []
    drafts = sum(1 for item in variants if isinstance(item, dict) and item.get("draft_path"))
    screenshots = preflight.get("screenshots") if isinstance(preflight.get("screenshots"), list) else []
    gui_evidence = preflight.get("gui_evidence") if isinstance(preflight.get("gui_evidence"), list) else []
    from .workflow import _gate_six_handoff_ready
    from .capcut_adapter import capcut_transition_scope

    verification = handoff.get("verification") if isinstance(handoff.get("verification"), dict) else {}
    deterministic_ready = _gate_six_handoff_ready(handoff)
    try:
        capcut_transition_scope(handoff)
        scope_text = (
            "仅现有 6 条逻辑轨 / 7 条物理轨可审；"
            "转场原生映射未验证，不在本次原生 Gate 6 批准范围。"
        )
    except ValueError:
        scope_text = "转场原生审核范围证据缺失。"
    gui_status = str(verification.get("gui_sample_status", "unknown"))
    sample_variant_id = str(verification.get("sample_variant_id") or preflight.get("sample_variant_id") or "—")
    raw_error = str(preflight.get("gui_error") or preflight.get("blocker") or "无")
    error_code = str(preflight.get("gui_error_code") or "无")
    attempts = str(preflight.get("gui_attempts") or "未执行")
    hash_rows = "".join(
        f'<li><code>{escape(str(item.get("variant_id", "—")))}</code> · '
        f'<span class="hash">spec {escape(str(item.get("spec_sha256") or "未登记"))}</span> · '
        f'<span class="hash">draft {escape(str(item.get("draft_sha256") or "未登记"))}</span></li>'
        for item in variants if isinstance(item, dict)
    )
    if deterministic_ready:
        deterministic_text = f"{drafts}/5 确定性草稿哈希已验证"
        if gui_status == "deferred":
            decision = "可进入 Wave 5（GUI 抽查待补）"
            gui_text = "GUI 抽查待补"
        elif gui_status == "passed":
            decision = "可进入 Wave 5（GUI 抽查已通过）"
            gui_text = "GUI 抽查已通过"
        else:
            decision = "可进入 Wave 5（GUI 抽查状态待确认）"
            gui_text = f"GUI 抽查：{gui_status}"
        title = "Gate 6 确定性产物待人工审核"
    else:
        deterministic_text = "确定性草稿哈希未通过"
        gui_text = f"GUI 抽查：{gui_status}"
        decision = "不可进入 Wave 5"
        title = "Gate 6 已阻塞"
    recovery = ""
    if not deterministic_ready and str(preflight.get("status", "unknown")) == "blocked":
        recovery = (
            '<h3>解锁后 5 步</h3><ol>'
            '<li>解锁 Mac</li><li>编译 5 个 CapCut 草稿</li>'
            '<li>分别开关字幕与动态包装</li><li>保存、关闭、重开并回读</li>'
            '<li>生成截图并停在人工 Gate 6</li></ol>'
        )
    return (
        f'<section class="gate-six"><h2>{title}</h2><p><strong>确定性校验：</strong>{escape(deterministic_text)}</p>'
        f'<p><strong>抽查版本：</strong>{escape(sample_variant_id)} · <strong>抽查状态：</strong>{escape(gui_text)}</p>'
        f'<p><strong>GUI 错误码：</strong>{escape(error_code)} · <strong>尝试次数：</strong>{escape(attempts)} · '
        f'<strong>原始错误：</strong>{escape(raw_error)}</p>'
        f'<details><summary>五版确定性草稿 SHA-256</summary><ul>{hash_rows or "<li>未登记</li>"}</ul></details>'
        f'<p class="risk"><strong>原生审核范围：</strong>{escape(scope_text)}</p>'
        f'<p><strong>{escape(decision)}</strong></p>'
        f'<div class="gate-six-metrics"><strong>草稿 {drafts}</strong><strong>截图 {len(screenshots)}</strong>'
        f'<strong>GUI 证据 {len(gui_evidence)}</strong></div>{recovery}</section>'
    )


def _gate_one_internal_reviews(job_dir: Path, gate_prefix: str) -> str:
    prefix = "" if gate_prefix == "../" else "gate_01/"
    gate_1a = "审批记录已登记" if _job_path(job_dir, "state/skill1_reviews/gate_1a.json").is_file() else "待人工审批"
    gate_1b = "审批记录已登记" if _job_path(job_dir, "state/skill1_reviews/gate_1b.json").is_file() else "待人工审批"
    package = "正式素材包已封装" if _job_path(job_dir, "artifacts/01_research/skill1_handoff.json").is_file() else "正式素材包尚未封装"
    return (
        '<section class="skill1-subgates"><h2>Skill 1 分层审核</h2><ul>'
        f'<li><a href="{escape(prefix + "gate_1a.html", quote=True)}">Gate 1-A · 整条素材分类</a> · {escape(gate_1a)}</li>'
        f'<li><a href="{escape(prefix + "gate_1b.html", quote=True)}">Gate 1-B · 精确镜头分类</a> · {escape(gate_1b)}</li>'
        f'<li>交接状态 · {escape(package)}</li></ul></section>'
    )


def _render(job_dir: Path, job: dict, gate_id: str, checkpoints: dict, risks: list, inputs: list, available_gates: set, *, media_prefix: str, gate_prefix: str, approvals=None) -> str:
    approvals = approvals or {}
    number = int(gate_id[-2:])
    stages, title = GATES[gate_id]
    evidence = []
    media = []
    if gate_id == "gate_01":
        evidence.extend(
            f'<li class="normal"><code>{escape(relative)}</code> <span class="hash">{digest[:12]}</span></li>'
            for relative, digest in inputs
        )
    for stage_id in stages:
        checkpoint = checkpoints.get(stage_id)
        if checkpoint is None:
            evidence.append(f'<li class="risk">缺少 Checkpoint：{escape(stage_id)}</li>')
            continue
        outputs = checkpoint.get("outputs") if isinstance(checkpoint.get("outputs"), list) else []
        validation = checkpoint.get("validation") if isinstance(checkpoint.get("validation"), dict) else {}
        status = str(checkpoint.get("status", "unknown"))
        validation_text = f' · validation {escape(str(validation.get("status", "unknown")))}' if status in _VALIDATED_STATUSES else ""
        evidence.append(
            f'<li class="normal"><strong>{escape(stage_id)}</strong> · revision {escape(str(checkpoint.get("revision", "?")))} '
            f'· status {escape(status)}{validation_text}</li>'
        )
        for item in outputs[:200]:
            if not isinstance(item, dict):
                continue
            relative = item.get("path")
            try:
                _job_path(job_dir, relative)
            except ValueError:
                risks.append((gate_id, f"产物路径无效：{str(relative)[:120]}"))
                continue
            if gate_id == "gate_01" and str(relative).startswith("reviews/gate_01/materials/"):
                # Candidate cards render these once; hashes remain in the validation report.
                continue
            evidence.append(
                f'<li class="normal"><code>{escape(str(relative))}</code> '
                f'<span class="hash">{escape(str(item.get("sha256", ""))[:12])}</span></li>'
            )
            suffix = Path(relative).suffix.lower()
            if suffix in _MEDIA:
                url = escape(media_prefix + quote(relative, safe="/"), quote=True)
                if suffix in {".png", ".jpg", ".jpeg"}:
                    media.append(f'<img loading="lazy" src="{url}" alt="{escape(str(item.get("artifact_id", "evidence")), quote=True)}">')
                elif suffix in {".mp3", ".wav", ".m4a"}:
                    media.append(f'<audio controls preload="none" src="{url}"></audio>')
                else:
                    media.append(f'<video controls preload="none" src="{url}"></video>')
    issue_rows = [
        f'<li class="risk"><strong>{escape(scope or "workflow")}</strong> · {escape(text)}</li>'
        for scope, text in risks if not scope or scope == gate_id
    ]
    if not issue_rows:
        issue_rows.append('<li class="normal">未发现阻断异常；正常证据仍可回查。</li>')
    nav = []
    for index, key in enumerate(GATES, 1):
        inner = f'<span>Gate {index}</span><small>{escape(_checkpoint_status(checkpoints, key, approvals))}</small>'
        css = f'gate{" current" if key == gate_id else ""}'
        if key in available_gates:
            nav.append(f'<a class="{css}" href="{escape(gate_prefix + key + "/index.html", quote=True)}">{inner}</a>')
        else:
            nav.append(f'<div class="{css}">{inner}</div>')
    nav = "".join(nav)
    command = f"python3 -m tiktok_remix workflow approve JOB_DIR --gate {gate_id} --decision approved --comment reviewed"
    can_approve = _gate_awaiting(checkpoints, gate_id) and approvals.get(gate_id) != "current"
    approval_section = (
        f'<h3>审批命令（只读页面）</h3><code>{escape(command)}</code>'
        if can_approve else '<h3>当前不可审批</h3>'
    )
    risk_count = sum(1 for scope, _ in risks if not scope or scope == gate_id) + sum("risk" in row for row in evidence)
    current_status = _checkpoint_status(checkpoints, gate_id, approvals)
    facts_html = _gate_one_product_facts(job_dir) if gate_id in {"gate_01", "gate_02"} else ""
    materials_html = ""
    if gate_id == "gate_01":
        materials_html = _gate_one_v3_workbench(job_dir, media_prefix)
        if materials_html is None:
            legacy_html, _ = _gate_one_materials(job_dir, media_prefix)
            materials_html = (
                '<p class="material-metrics">V3 工作台未生成，以下为 V2 兼容视图。</p>'
                + legacy_html
            )
    subgates_html = _gate_one_internal_reviews(job_dir, gate_prefix) if gate_id == "gate_01" and _job_path(job_dir, "reviews/gate_01/gate_1a.html").is_file() else ""
    copy_html = _gate_two_copy(job_dir) if gate_id == "gate_02" else ""
    scene_html = (_gate_three_scene_plan(job_dir, media_prefix) + _gate_three_formal_package(job_dir, media_prefix)) if gate_id == "gate_03" else ""
    audio_html = _gate_four_audio(job_dir, media_prefix) if gate_id == "gate_04" else ""
    comparison_html = _gate_five_comparison(job_dir, media_prefix) if gate_id == "gate_05" else ""
    gate_six_html = _gate_six_status(job_dir) if gate_id == "gate_06" else ""
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(job["job_id"])} · Gate {number}</title>
<style>
:root{{--bg:#f4f6f8;--panel:#fff;--line:#dfe3e8;--ink:#15202b;--muted:#657383;--accent:#1665d8;--risk:#b42318;--riskbg:#fff3f1}}
*{{box-sizing:border-box}} body{{margin:0;min-width:320px;background:var(--bg);color:var(--ink);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}}
header{{height:84px;padding:18px 28px;background:#101722;color:#fff;display:flex;align-items:center;justify-content:space-between}} h1{{font-size:20px;margin:0}} header p{{margin:4px 0 0;color:#aeb9c6}} .metrics{{display:flex;gap:24px}} .metric strong{{display:block;font-size:19px}} .metric small{{color:#aeb9c6}}
.layout{{display:grid;grid-template-columns:220px minmax(580px,1fr) 340px;gap:16px;padding:16px;min-height:calc(100vh - 84px)}} .gate-one-page .layout{{grid-template-columns:170px minmax(0,1fr) 260px}} .gate-three-page .layout{{grid-template-columns:130px minmax(780px,1fr) 220px}} nav,.evidence,.issues{{background:var(--panel);border:1px solid var(--line);border-radius:10px}} nav{{padding:10px;position:sticky;top:16px;height:max-content}} .gate{{display:flex;justify-content:space-between;gap:8px;padding:12px;color:var(--ink);text-decoration:none;border-left:3px solid transparent}} .gate+ .gate{{border-top:1px solid #edf0f2}} .gate.current{{background:#eef5ff;border-left-color:var(--accent);color:var(--accent)}} .gate small{{color:var(--muted)}}
.evidence,.issues{{padding:20px}} h2{{font-size:17px;margin:0 0 14px}} h3{{font-size:14px;margin:22px 0 8px}} ul{{padding:0;margin:0;list-style:none}} li{{padding:10px 0;border-bottom:1px solid #edf0f2}} code{{font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;overflow-wrap:anywhere}} .hash{{color:var(--muted);margin-left:8px}} .risk{{color:var(--risk);background:var(--riskbg);padding:10px;margin:6px 0;border:0;border-radius:6px}} .media{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}} video,audio,img{{display:block;width:100%;max-height:320px;object-fit:contain;background:#0c1118;border-radius:6px}} .toolbar{{display:flex;gap:8px;margin-bottom:12px}} button{{border:1px solid var(--line);background:#fff;padding:7px 10px;border-radius:6px;font:600 12px/1.2 inherit;cursor:pointer}} .approve{{margin-top:18px;padding-top:16px;border-top:1px solid var(--line)}} .approve code{{display:block;padding:10px;background:#f3f5f7;border-radius:6px;user-select:all}} body.only-risk .normal{{display:none}}
.materials-review{{margin-top:0;padding-bottom:20px;border-bottom:1px solid var(--line)}} .material-metrics{{margin-bottom:12px;color:var(--muted)}} .materials-controls{{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:14px}} .materials-controls input{{width:100%;padding:8px;border:1px solid var(--line);border-radius:6px;font:inherit}} .materials-controls button.active{{background:var(--accent);border-color:var(--accent);color:#fff}} .candidate-grid{{display:grid;gap:12px}} .candidate-card{{display:grid;grid-template-columns:260px 1fr;gap:14px;border:1px solid var(--line);border-radius:8px;padding:12px}} .candidate-card[hidden]{{display:none}} .candidate-preview img{{height:150px;max-height:150px}} .candidate-detail h3,.script-segment h3{{margin:0 0 4px}} dl{{display:grid;grid-template-columns:110px 1fr;gap:5px 10px;margin:10px 0 0}} dt{{font-weight:600;color:var(--muted)}} dd{{margin:0;overflow-wrap:anywhere}} .material-empty{{color:var(--muted);padding:10px 0}} .copy-review,.scene-review,.audio-review{{padding-bottom:20px;border-bottom:1px solid var(--line)}} .audio-review pre{{white-space:pre-wrap;background:#f3f5f7;padding:12px;border-radius:6px}} .script-segment{{border:1px solid var(--line);border-radius:8px;padding:12px;margin-top:10px}} .scene-timeline{{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:14px}} .formal-preview-grid{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px}} .formal-preview-grid img,.formal-preview-grid video{{height:140px}}
.scene-review-summary p{{color:var(--muted);margin-top:-8px}} .scene-review-head{{display:grid;grid-template-columns:70px 210px minmax(220px,.8fr) minmax(280px,1fr);background:#edf2f8;border:1px solid #ccd6e2;border-radius:8px 8px 0 0}} .scene-review-head strong{{padding:10px;border-right:1px solid #d5dee9}} .scene-review-head strong:last-child{{border-right:0}} .scene-review-row{{display:grid;grid-template-columns:70px 210px minmax(0,1fr);border:1px solid #d7e0eb;border-top:0}} .segment-role,.segment-copy{{padding:12px;border-right:1px solid #d7e0eb}} .segment-role{{background:#f5f8fc}} .segment-role strong{{display:inline-block;padding:3px 7px;border-radius:12px;background:#e3ecff;color:#2455ae}} .segment-role h3{{margin:8px 0 2px}} .segment-role p{{color:var(--accent);font-weight:700}} .segment-copy>span{{font-size:11px;color:var(--muted);font-weight:700}} .segment-copy>p{{font-size:15px;font-weight:650}} .segment-copy dl{{grid-template-columns:70px 1fr;font-size:12px}} .scene-pairs{{min-width:0}} .scene-pair{{display:grid;grid-template-columns:minmax(220px,.8fr) minmax(280px,1fr);border-bottom:1px solid #d7e0eb}} .scene-pair:last-child{{border-bottom:0}} .scene-visual,.scene-audit{{padding:12px}} .scene-visual{{border-right:1px solid #d7e0eb}} .scene-title{{display:flex;align-items:center;justify-content:space-between;gap:8px}} .scene-title h3,.scene-audit h3{{margin:0 0 8px}} .scene-title strong{{color:var(--accent)}} .scene-visual img{{width:100%;height:180px;object-fit:contain;background:#111}} .scene-visual code,.scene-visual small{{display:block;margin-top:6px;color:var(--muted)}} .scene-audit dl{{grid-template-columns:95px 1fr;font-size:12px}} .scene-audit dd{{padding:3px 6px;border-radius:4px}} .fact-field{{background:#eaf8f0;color:#176c42}} .sound-field{{background:#fff5df;color:#8b5600}} .rhythm-field{{background:#f2eefb;color:#62449a}} .risk-field{{background:#fff0ef;color:#9f302b}}
.gate-one-modebar,.gate-one-filters{{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:14px}} .gate-one-modebar button.active,.gate-one-filters button.active{{background:var(--accent);border-color:var(--accent);color:#fff}} .gate-one-filters input{{flex:1 0 100%;padding:8px;border:1px solid var(--line);border-radius:6px;font:inherit}} .gate-one-filters select{{padding:7px;border:1px solid var(--line);border-radius:6px;background:#fff}} [data-review-mode][hidden],.gate-one-panel[hidden]{{display:none}} .gate-one-three-pane{{display:grid;grid-template-columns:minmax(180px,.8fr) minmax(400px,1.7fr) minmax(220px,1fr);gap:12px}} .gate-one-queue{{display:grid;align-content:start;gap:8px}} .gate-one-queue button{{display:grid;gap:4px;text-align:left;width:100%}} .gate-one-queue button.active{{border-color:var(--accent);background:#eef5ff;color:var(--accent)}} .gate-one-queue small{{color:var(--muted)}} .gate-one-asset-panels,.gate-one-shot-panels{{grid-column:2/4}} .gate-one-panel{{display:grid;grid-template-columns:minmax(0,1.7fr) minmax(200px,1fr);gap:12px}} .gate-one-main,.gate-one-decision{{border:1px solid var(--line);border-radius:8px;padding:12px;min-width:0}} .gate-one-main h3,.gate-one-decision h3{{margin-top:0}} .gate-one-decision.ineligible{{border-color:#f0b7b1;background:var(--riskbg)}} .gate-one-evidence-strip{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}} .gate-one-evidence-strip img,.gate-one-evidence-strip video{{height:160px}} .gate-one-evidence-strip figcaption{{font-size:11px;color:var(--muted);overflow-wrap:anywhere}} .gate-one-remediation{{color:#9a4f00;background:#fff7e8;border-radius:6px;padding:8px}} .gate-one-queue-detail img{{max-height:280px}}
.skill1-subgates,.packaging-comparison,.gate-six{{padding-bottom:20px;border-bottom:1px solid var(--line)}} .skill1-subgates a{{color:var(--accent);font-weight:600}} .packaging-pair{{border:1px solid var(--line);border-radius:8px;padding:12px;margin-top:12px}} .packaging-pair h3{{margin:0 0 10px}} .packaging-videos{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}} figure{{margin:0}} figcaption{{font-weight:600;margin-bottom:6px}} .gate-six-metrics{{display:flex;gap:10px}} .gate-six-metrics strong{{padding:8px 10px;background:var(--riskbg);color:var(--risk);border-radius:6px}} .gate-six ol{{padding-left:22px}}
@media(max-width:1350px){{.layout,.gate-one-page .layout,.gate-three-page .layout{{grid-template-columns:1fr}} nav{{position:static}}}}
@media(max-width:900px){{.gate-one-three-pane,.gate-one-panel{{grid-template-columns:1fr}} .gate-one-asset-panels,.gate-one-shot-panels{{grid-column:auto}} .gate-one-evidence-strip{{grid-template-columns:1fr 1fr}}}}
@media(max-width:640px){{.gate-one-evidence-strip,.candidate-card,.packaging-videos{{grid-template-columns:1fr}}}}
</style></head><body class="{'gate-one-page' if gate_id == 'gate_01' else 'gate-three-page' if gate_id == 'gate_03' else ''}">
<header><div><h1>{escape(job["job_id"])} · Gate {number}</h1><p>{escape(title)} · {escape(current_status)}</p></div><div class="metrics"><div class="metric"><strong>{risk_count}</strong><small>异常/缺口</small></div><div class="metric"><strong>6</strong><small>固定 Gate</small></div></div></header>
<div class="layout"><nav aria-label="Gate 导航">{nav}</nav>
<main class="evidence">{facts_html}{subgates_html}{materials_html}{copy_html}{scene_html}{audio_html}{comparison_html}{gate_six_html}<section class="formal-evidence"><h2>当前正式证据</h2><div class="toolbar"><button type="button" data-filter="risk">仅看异常</button><button type="button" data-filter="all">查看全部</button></div><ul>{''.join(evidence)}</ul>{'<h3>媒体预览</h3><div class="media">'+''.join(media)+'</div>' if media else ''}</section></main>
<aside class="issues"><h2>异常与待审批</h2><ul>{''.join(issue_rows)}</ul><section class="approve">{approval_section}</section></aside></div>
<script>(function(){{var search=document.querySelector('[data-material-search]'),activeFilter='all';function filter(value){{document.querySelectorAll('[data-candidate-card]').forEach(function(card){{var labels=(card.dataset.labels||'').toLowerCase(),text=(card.dataset.search||'').toLowerCase(),show=true;if(value==='quality')show=Number(card.dataset.quality)<70;else if(value==='risk')show=!!card.dataset.risk;else if(value==='status')show=card.dataset.status==='ineligible';else if(value!=='all')show=labels.indexOf(value.toLowerCase())!==-1;if(search&&search.value)show=show&&text.indexOf(search.value.toLowerCase())!==-1;card.hidden=!show}});document.querySelectorAll('.materials-review [data-filter]').forEach(function(button){{button.classList.toggle('active',button.dataset.filter===value)}})}}document.querySelectorAll('[data-filter]').forEach(function(button){{button.addEventListener('click',function(){{var value=button.dataset.filter;if(value==='risk'&&!button.closest('.materials-review'))document.body.classList.toggle('only-risk',true);else{{document.body.classList.remove('only-risk');activeFilter=value;filter(activeFilter)}}}})}});if(search)search.addEventListener('input',function(){{filter(activeFilter)}})}})() </script>
<script>(function(){{
var root=document.querySelector('[data-gate-one-workbench]');if(!root)return;
function select(cardSelector,panelSelector,attribute,value){{root.querySelectorAll(cardSelector).forEach(function(card){{card.classList.toggle('active',card.getAttribute(attribute)===value)}});root.querySelectorAll(panelSelector).forEach(function(panel){{panel.hidden=panel.getAttribute(attribute)!==value}})}}
root.querySelectorAll('[data-review-mode-button]').forEach(function(button){{button.addEventListener('click',function(){{var mode=button.dataset.reviewModeButton;root.querySelectorAll('[data-review-mode-button]').forEach(function(item){{var active=item===button;item.classList.toggle('active',active);item.setAttribute('aria-pressed',String(active))}});root.querySelectorAll('[data-review-mode]').forEach(function(section){{section.hidden=section.dataset.reviewMode!==mode}})}})}});
root.querySelectorAll('[data-asset-card]').forEach(function(button){{button.addEventListener('click',function(){{select('[data-asset-card]','[data-asset-panel]','data-source-id',button.dataset.sourceId)}})}});
root.querySelectorAll('[data-shot-card]').forEach(function(button){{button.addEventListener('click',function(){{select('[data-shot-card]','[data-shot-panel]','data-shot-id',button.dataset.shotId)}})}});
var risk='all',search=root.querySelector('[data-shot-search]'),action=root.querySelector('[data-action-filter]'),body=root.querySelector('[data-body-filter]'),status=root.querySelector('[data-status-filter]');
function applyShotFilters(){{var first=null;root.querySelectorAll('[data-shot-card]').forEach(function(card){{var show=risk==='all'||card.getAttribute('data-'+risk.replace('_','-'))==='1';if(search&&search.value)show=show&&(card.dataset.search||'').indexOf(search.value.toLowerCase())!==-1;if(action&&action.value!=='all')show=show&&card.dataset.action===action.value;if(body&&body.value!=='all')show=show&&card.dataset.body===body.value;if(status&&status.value!=='all')show=show&&card.dataset.status===status.value;card.hidden=!show;if(show&&!first)first=card}});if(first)select('[data-shot-card]','[data-shot-panel]','data-shot-id',first.dataset.shotId);else root.querySelectorAll('[data-shot-panel]').forEach(function(panel){{panel.hidden=true}})}}
root.querySelectorAll('[data-shot-filter]').forEach(function(button){{button.addEventListener('click',function(){{risk=button.dataset.shotFilter;root.querySelectorAll('[data-shot-filter]').forEach(function(item){{var active=item===button;item.classList.toggle('active',active);item.setAttribute('aria-pressed',String(active))}});applyShotFilters()}})}});if(search)search.addEventListener('input',applyShotFilters);[action,body,status].forEach(function(control){{if(control)control.addEventListener('change',applyShotFilters)}});
}})()</script>
</body></html>'''


def _build_review(job_dir: Path, gate_id: str, checkpoint_overrides=None) -> Path:
    if gate_id not in GATES:
        raise ValueError("invalid gate")
    job_dir = Path(job_dir)
    job = _load_job(job_dir)
    checkpoints, risks = _checkpoints(job_dir, job["job_id"], checkpoint_overrides)
    risks.extend(_errors(job_dir, job["job_id"], checkpoints))
    inputs, input_risks = _inputs(job_dir)
    risks.extend(input_risks)
    _, approval_risks = _approval_states(job_dir)
    risks.extend(approval_risks)
    gate_path = _job_path(job_dir, f"reviews/{gate_id}/index.html")
    root_path = _job_path(job_dir, "reviews/index.html")
    available = _existing_gates(job_dir) | {gate_id}
    if gate_id == "gate_01":
        subgate_inputs = (
            _job_path(job_dir, "artifacts/01_research/replacement_pools.json"),
            _job_path(job_dir, "artifacts/01_research/purpose_match_index.json"),
        )
        subgate_pages = tuple(
            _job_path(job_dir, f"reviews/gate_01/gate_{suffix}.html")
            for suffix in ("1a", "1b")
        )
        if all(path.is_file() for path in subgate_inputs) and not all(path.is_file() for path in subgate_pages):
            from .materials import build_skill1_gate_reviews
            build_skill1_gate_reviews(job_dir)
    gate_html = _render(
        job_dir, job, gate_id, checkpoints, list(risks), inputs, available,
        media_prefix="../../", gate_prefix="../",
    )
    _validate_review_html(gate_html)
    atomic_write_text(gate_path, gate_html)
    approval_states, _ = _approval_states(job_dir)
    root_html = _render(
        job_dir, job, gate_id, checkpoints, list(risks), inputs,
        _existing_gates(job_dir), media_prefix="../", gate_prefix="",
        approvals=approval_states,
    )
    _validate_review_html(root_html)
    atomic_write_text(root_path, root_html)
    return gate_path


def build_review(job_dir: Path, gate_id: str) -> Path:
    return _build_review(job_dir, gate_id)


def approval_is_current(job_dir: Path, gate_id: str) -> bool:
    if gate_id not in GATES:
        return False
    job_dir = Path(job_dir)
    try:
        job = _load_job(job_dir)
        approval = read_approval(job_dir, gate_id)
        if not _approval_payload_valid(job_dir, approval, job["job_id"], gate_id):
            return False
        review_path = f"reviews/{gate_id}/index.html"
        review = _job_path(job_dir, approval["review_path"])
        refs = approval["checkpoint_refs"]
        if (approval.get("decision") != "approved" or approval.get("job_id") != job["job_id"]
                or approval.get("gate_id") != gate_id or approval.get("review_path") != review_path
                or not review.is_file() or review_sha256(review) != approval.get("review_sha256")
                or not isinstance(refs, list) or not refs):
            return False
        stages = [str(ref.get("checkpoint_id", "")).removeprefix("checkpoint_") for ref in refs]
        allowed = [list(GATES[gate_id][0])]
        if gate_id == "gate_05":
            allowed.append(["06_edit"])
        if stages not in allowed:
            return False
        for stage_id, ref in zip(stages, refs):
            path = checkpoint_path(job_dir, stage_id)
            payload = _json_object(path)
            if (payload is None or payload.get("job_id") != job["job_id"]
                    or payload.get("checkpoint_id") != ref.get("checkpoint_id")
                    or payload.get("revision") != ref.get("revision")
                    or review_sha256(path) != ref.get("sha256")
                    or payload.get("status") not in _VALIDATED_STATUSES
                    or not _outputs_valid(job_dir, payload)):
                return False
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False
