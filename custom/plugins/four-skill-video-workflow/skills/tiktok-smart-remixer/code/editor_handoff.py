import copy
import hashlib
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import wave
import zlib
import uuid
from pathlib import Path
from typing import Optional

from tiktok_remix.capcut_adapter import (
    capcut_packaging_spec,
    capcut_runtime_identity,
    capcut_transition_scope,
    capcut_template_sha256,
    formal_capcut_packaging_spec,
    verify_capcut_profile,
)
from tiktok_remix.io import atomic_write_json
from tiktok_remix.jianying_adapter import (
    jianying_packaging_manifest,
    packaging_snapshot_matches,
    verify_jianying_profile,
)
from tiktok_remix.packaging_contract import load_capability_registry
from tiktok_remix.packaging import roughcut_timeline_path


CHECK_TIMEOUT = 30
COMPILE_TIMEOUT = 120
_CAPCUT_PLACEHOLDER = re.compile(r"^##_draftpath_placeholder_[A-Za-z0-9-]{8,64}_##/(.+)$")


def _capcut_asset_path(draft: Path, raw_path: str) -> Path:
    """Resolve absolute compiler paths and CapCut's post-import placeholders."""
    draft = Path(draft).resolve(strict=True)
    match = _CAPCUT_PLACEHOLDER.fullmatch(raw_path) if isinstance(raw_path, str) else None
    candidate = draft / match.group(1) if match else Path(raw_path)
    resolved = candidate.resolve(strict=True)
    try:
        resolved.relative_to(draft)
    except ValueError as error:
        raise ValueError("invalid native CapCut asset binding") from error
    return resolved


def _rebind_modern_capcut_metadata(draft_dir: Path) -> None:
    root = Path(draft_dir).resolve(strict=True)
    info_path = root / "draft_info.json"
    info = _json_object(info_path, "compiled CapCut timeline")
    if (
        root.is_symlink()
        or re.fullmatch(r"[A-Za-z0-9-]{8,64}", info.get("id", "")) is None
        or not isinstance(info.get("name"), str)
        or not isinstance(info.get("duration"), int)
    ):
        raise ValueError("invalid modern CapCut timeline metadata")
    meta_path = root / "draft_meta_info.json"
    meta = _json_object(meta_path, "CapCut draft metadata")
    old_root = Path(meta.get("draft_fold_path", ""))
    for collection in info.get("materials", {}).values():
        if not isinstance(collection, list):
            continue
        for material in collection:
            path = material.get("path") if isinstance(material, dict) else None
            if not isinstance(path, str):
                continue
            placeholder = _CAPCUT_PLACEHOLDER.fullmatch(path)
            if placeholder:
                material["path"] = str(root / placeholder.group(1))
                continue
            if not (old_root.is_absolute() and old_root != root and Path(path).is_absolute()):
                continue
            try:
                relative = Path(path).relative_to(old_root)
            except ValueError:
                continue
            material["path"] = str(root / relative)
    atomic_write_json(info_path, info)
    timeline_dir = root / "Timelines" / info["id"]
    if not timeline_dir.is_dir() or timeline_dir.is_symlink():
        raise ValueError("invalid modern CapCut timeline directory")
    for target in (root / "template-2.tmp", timeline_dir / "draft_info.json", timeline_dir / "template-2.tmp"):
        temporary = target.with_name(f".{target.name}.partial")
        temporary.write_bytes(info_path.read_bytes())
        os.replace(temporary, target)
    meta.update(
        draft_id=info["id"], draft_name=info["name"],
        draft_fold_path=str(root), draft_json_file=str(info_path),
        draft_root_path=str(root.parent), tm_duration=info["duration"],
    )
    atomic_write_json(meta_path, meta)


def _sync_modern_capcut_timeline(draft_dir: Path) -> None:
    """Mirror a compiled 9.1 timeline into the native Timelines main slot."""
    root = Path(draft_dir).resolve(strict=True)
    draft_path = root / "draft_info.json"
    compiled = _json_object(draft_path, "compiled CapCut timeline")
    timeline_id = compiled.get("id")
    if (
        root.is_symlink()
        or re.fullmatch(r"[A-Za-z0-9-]{8,64}", timeline_id or "") is None
        or not isinstance(compiled.get("name"), str)
        or not isinstance(compiled.get("duration"), int)
        or not isinstance(compiled.get("tracks"), list)
    ):
        raise ValueError("invalid modern CapCut timeline")
    project_path = root / "Timelines" / "project.json"
    project = _json_object(project_path, "CapCut timeline project")
    timelines = project.get("timelines")
    old_id = project.get("main_timeline_id")
    if (
        not isinstance(timelines, list) or len(timelines) != 1
        or re.fullmatch(r"[A-Za-z0-9-]{8,64}", old_id or "") is None
        or timelines[0].get("id") != old_id
    ):
        raise ValueError("unsupported CapCut timeline template")
    old_dir, current_dir = root / "Timelines" / old_id, root / "Timelines" / timeline_id
    if not old_dir.is_dir() or old_dir.is_symlink() or (current_dir.exists() and current_dir != old_dir):
        raise ValueError("invalid CapCut timeline mirror")
    if current_dir != old_dir:
        os.replace(old_dir, current_dir)
    for name in ("draft_info.json", "template-2.tmp"):
        source, target = root / name, current_dir / name
        temporary = target.with_name(f".{name}.partial")
        temporary.write_bytes(source.read_bytes())
        os.replace(temporary, target)
    stale_mini = current_dir / "attachment" / "patch" / "mini_draft.json"
    if stale_mini.is_file() and not stale_mini.is_symlink():
        stale_mini.unlink()
    project.update(id=timeline_id, main_timeline_id=timeline_id)
    project["timelines"][0]["id"] = timeline_id
    atomic_write_json(project_path, project)
    layout_path = root / "timeline_layout.json"
    layout = _json_object(layout_path, "CapCut timeline layout")
    dock_items = layout.get("dockItems")
    if (
        not isinstance(dock_items, list) or len(dock_items) != 1
        or dock_items[0].get("timelineIds") != [old_id]
    ):
        raise ValueError("unsupported CapCut timeline layout")
    dock_items[0]["timelineIds"] = [timeline_id]
    atomic_write_json(layout_path, layout)
    _rebind_modern_capcut_metadata(root)


def _silent_wav(path: Path, duration_us: int) -> dict:
    if not isinstance(duration_us, int) or duration_us <= 0:
        raise ValueError("invalid sfx placeholder duration")
    sample_rate = 8_000
    frames = math.ceil(duration_us * sample_rate / 1_000_000)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(sample_rate)
        stream.writeframes(b"\0" * frames * 2)
    content = buffer.getvalue()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file() or path.read_bytes() != content:
        temporary = path.with_name(f".{path.name}.partial")
        temporary.write_bytes(content)
        os.replace(temporary, path)
    return {
        "asset_id": "sfx_placeholder", "kind": "placeholder_silence",
        "file": str(path.resolve()), "sha256": _sha256(path),
        "size_bytes": path.stat().st_size, "duration_us": duration_us,
        "volume": 0.0,
    }


def _selected_sfx_assets(root: Path, packaging: dict) -> list[dict]:
    """Expose only byte-verified event assets for the Gate 5 selected variant."""
    root = Path(root).resolve(strict=True)
    selected = packaging.get("selected_variant_id")
    decisions = packaging.get("sfx_packaging", {}).get("decisions", [])
    assets = []
    for decision in decisions:
        if decision.get("variant_id") != selected or decision.get("state") != "selected":
            continue
        asset_id, expected = decision.get("asset_id"), decision.get("asset_sha256")
        if not isinstance(asset_id, str) or re.fullmatch(r"[A-Za-z0-9_]+", asset_id) is None:
            raise ValueError("invalid selected SFX asset")
        if any(item["asset_id"] == asset_id for item in assets):
            continue
        path = (root / f"artifacts/07_compose/sfx-assets/{asset_id}.mp3").resolve()
        try:
            path.relative_to(root)
        except ValueError as error:
            raise ValueError("SFX asset integrity mismatch") from error
        if not path.is_file() or not _sha256(path) == expected:
            raise ValueError("SFX asset integrity mismatch")
        assets.append({
            "asset_id": asset_id, "kind": "sfx", "file": str(path),
            "sha256": expected, "size_bytes": path.stat().st_size,
        })
    return assets


def compile_capcut_draft(spec_path: Path, output_dir: Path, profile: dict, *, allowed_root: Optional[Path] = None) -> dict:
    """Compile through the locked 0.15 runtime and same-version blank template."""
    spec_path, output_dir = Path(spec_path).resolve(strict=True), Path(output_dir)
    runtime, template = profile.get("runtime", {}), profile.get("template", {})
    if profile.get("required_targets") != ["capcut"]:
        raise ValueError("CapCut must be the only required target on macOS")
    current_runtime = capcut_runtime_identity(runtime.get("requested_path"), runtime.get("node_path"))
    if current_runtime != runtime:
        raise ValueError("CapCut runtime identity changed")
    template_path = Path(template.get("path", ""))
    if capcut_template_sha256(template_path) != template.get("sha256"):
        raise ValueError("CapCut blank-template identity changed")
    drafts_root = Path(profile.get("drafts_root", "")).resolve(strict=True)
    target_root = drafts_root if allowed_root is None else Path(allowed_root).resolve(strict=True)
    if output_dir.parent.resolve(strict=True) != target_root or output_dir.exists() or target_root.is_symlink():
        raise ValueError("unsafe CapCut draft output")
    module = Path(runtime["resolved_path"]).with_name("compile.js")
    if not module.is_file():
        raise ValueError("CapCut compile module unavailable")
    code = (
        'import {readFileSync} from "node:fs";'
        'import {pathToFileURL} from "node:url";'
        'const [m,s,t,o]=process.argv.slice(1);'
        'const {parseSpec,compileDraft}=await import(pathToFileURL(m));'
        'const result=compileDraft(parseSpec(readFileSync(s,"utf8")),{specDir:new URL(".",pathToFileURL(s)).pathname,templateDir:t,outDir:o});'
        'process.stdout.write(JSON.stringify(result));'
    )
    result = subprocess.run(
        [runtime["node_path"], "-e", code, str(module), str(spec_path), str(template_path), str(output_dir)],
        capture_output=True, text=True, timeout=COMPILE_TIMEOUT, check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "CapCut compile failed")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("invalid CapCut compile output") from error
    if payload.get("ok") is not True or Path(payload.get("draft_path", "")).resolve() != output_dir.resolve():
        raise RuntimeError("invalid CapCut compile result")
    _sync_modern_capcut_timeline(output_dir)
    return payload


def check_capcut_spec(spec_path: Path, profile: dict) -> dict:
    runtime = profile.get("runtime", {})
    if capcut_runtime_identity(runtime.get("requested_path"), runtime.get("node_path")) != runtime:
        raise ValueError("CapCut runtime identity changed")
    result = subprocess.run(
        [runtime["requested_path"], "compile", str(Path(spec_path).resolve(strict=True)), "--check"],
        capture_output=True, text=True, timeout=CHECK_TIMEOUT, check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "CapCut spec check failed")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("invalid CapCut spec-check output") from error
    if payload.get("ok") is not True or payload.get("write") is not False:
        raise RuntimeError("invalid CapCut spec-check result")
    return payload


def prepare_capcut_handoff(job_dir: Path, *, blocker: Optional[str] = None) -> dict:
    """Build hash-bound specs without touching the CapCut drafts directory."""
    from .framework import schema_matches, utc_now

    root = Path(job_dir).resolve(strict=True)
    load = lambda relative: _json_object(root / relative, relative)
    packaging = load("artifacts/07_compose/packaging.json")
    assets = load("artifacts/05_assets_audio/asset_manifest.json")
    timings = load("artifacts/05_assets_audio/timings.json")
    sources = load("inputs/manifest.json")
    profile = load("templates/capcut.json")
    if capcut_runtime_identity(profile["runtime"]["requested_path"], profile["runtime"]["node_path"]) != profile["runtime"]:
        raise ValueError("CapCut runtime identity changed")
    if capcut_template_sha256(profile["template"]["path"]) != profile["template"]["sha256"]:
        raise ValueError("CapCut blank-template identity changed")

    output = root / "artifacts" / "08_capcut"
    placeholder = _silent_wav(output / "assets" / "sfx_placeholder.wav", timings.get("duration_us"))
    placeholder_record = dict(placeholder, file=Path(placeholder["file"]).relative_to(root).as_posix())
    source_current = 0
    for source in sources.get("sources", []):
        path = Path(source.get("original_path", ""))
        if not path.is_file() or path.stat().st_size != source.get("size_bytes") or _sha256(path) != source.get("sha256"):
            raise ValueError(f"source integrity mismatch: {source.get('source_id')}")
        source_current += 1
    absolute_assets = copy.deepcopy(assets)
    for asset in absolute_assets.get("assets", []):
        path = Path(asset.get("file", ""))
        if not path.is_absolute():
            path = root / path
        if not path.is_file() or path.stat().st_size != asset.get("size_bytes") or _sha256(path) != asset.get("sha256"):
            raise ValueError(f"asset integrity mismatch: {asset.get('asset_id')}")
        asset["file"] = str(path.resolve())
    absolute_assets.setdefault("assets", []).append(placeholder)
    absolute_assets["assets"].extend(_selected_sfx_assets(root, packaging))

    variants = packaging.get("variants")
    if not isinstance(variants, list) or len(variants) != 5:
        raise ValueError("formal CapCut handoff requires five variants")
    if [variant.get("variant_id") for variant in variants] != [f"version_{index:03d}" for index in range(1, 6)]:
        raise ValueError("formal CapCut handoff requires version_001 through version_005")
    specs = output / "specs"
    specs.mkdir(parents=True, exist_ok=True)
    records = []
    for variant in variants:
        variant_id = variant.get("variant_id")
        expected = f"renders/variants/{variant_id}/timeline.json"
        if variant.get("timeline_path") != expected:
            raise ValueError("invalid CapCut timeline path")
        timeline_path = root / expected
        if _sha256(timeline_path) != variant.get("timeline_sha256"):
            raise ValueError("CapCut timeline hash mismatch")
        spec = formal_capcut_packaging_spec(
            load(expected), packaging, absolute_assets, profile, timings, sources,
        )
        spec_path = specs / f"{variant_id}.json"
        atomic_write_json(spec_path, spec["compile_spec"])
        check = check_capcut_spec(spec_path, profile)
        check_path = specs / f"{variant_id}.check.json"
        atomic_write_json(check_path, check)
        records.append({
            "variant_id": variant_id,
            "spec_path": spec_path.relative_to(root).as_posix(),
            "spec_sha256": _sha256(spec_path),
            "check_path": check_path.relative_to(root).as_posix(),
            "check_sha256": _sha256(check_path),
            "logical_tracks": spec["logical_tracks"],
            "transition_motion": spec["transition_motion"],
            "draft_name": spec["compile_spec"]["name"],
            "draft_path": None,
            "draft_sha256": None,
            "gui_evidence_path": None,
            "gui_evidence_sha256": None,
            "status": "blocked" if blocker else "preparing",
        })
    payload = {
        "schema_version": "1.0.0", "artifact_id": "capcut_handoff",
        "job_id": packaging["job_id"], "revision": 1, "generated_at": utc_now(),
        "produced_by": {"stage": "08_capcut_final", "module": "tiktok-smart-remixer", "version": "2.0.0"},
        "input_refs": [
            {"ref_type": "artifact", "ref_id": "packaging", "revision": packaging["revision"]},
            {"ref_type": "artifact", "ref_id": "asset_manifest", "revision": assets["revision"]},
            {"ref_type": "template", "ref_id": "templates/capcut.json"},
        ],
        "extensions": {}, "version": "1.0", "required_targets": ["capcut"],
        "source_integrity": {"current": source_current, "total": len(sources.get("sources", []))},
        "sfx_placeholder": placeholder_record,
        "profile": profile, "variants": records,
        "verification": {
            "deterministic_status": "blocked",
            "gui_sample_status": "deferred",
            "sample_variant_id": "version_003",
        },
        "status": "blocked" if blocker else "preparing", "blocker": blocker,
    }
    schema = _json_object(Path(__file__).resolve().parents[3] / "schemas" / "capcut-handoff.schema.json", "CapCut handoff schema")
    if not schema_matches(payload, schema):
        raise ValueError("CapCut handoff schema mismatch")
    handoff_path = output / "handoff.json"
    atomic_write_json(handoff_path, payload)
    review = {
        "version": "1.0", "gate_id": "gate_06",
        "status": "blocked" if blocker else "preparing",
        "handoff_sha256": _sha256(handoff_path),
        **capcut_transition_scope(payload),
        "checks": ["six_core_tracks"], "screenshots": [], "gui_evidence": [], "blocker": blocker,
    }
    review_schema = _json_object(Path(__file__).resolve().parents[3] / "schemas" / "final-review.schema.json", "final review schema")
    if not schema_matches(review, review_schema):
        raise ValueError("final review schema mismatch")
    review_dir = root / "reviews" / "gate_06"
    review_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(review_dir / "preflight.json", review)
    return payload


def finalize_capcut_handoff(job_dir: Path, gui_results: dict) -> dict:
    """Bind one unsigned host-reported GUI sample for subsequent human Gate 6."""
    from .framework import schema_matches
    from .capcut_ui import HostReportedGuiEvidence

    root = Path(job_dir).resolve(strict=True)
    handoff_path = root / "artifacts" / "08_capcut" / "handoff.json"
    handoff = copy.deepcopy(_json_object(handoff_path, "CapCut handoff"))
    variants = handoff.get("variants", [])
    expected_ids = {item.get("variant_id") for item in variants}
    if not all(isinstance(item, HostReportedGuiEvidence) for item in gui_results.values()):
        raise ValueError("host-reported GUI evidence required")
    verification = handoff.get("verification")
    sample_variant_id = verification.get("sample_variant_id") if isinstance(verification, dict) else None
    if (
        handoff.get("status") != "deferred"
        or len(variants) != 5
        or not isinstance(verification, dict)
        or verification.get("deterministic_status") != "passed"
        or sample_variant_id not in expected_ids
        or set(gui_results) != {sample_variant_id}
    ):
        raise ValueError("incomplete CapCut GUI sample evidence")
    profile = handoff["profile"]
    if profile.get("app") != {"bundle_id": "com.lemon.lvoverseas", "version": "9.1.0"}:
        raise ValueError("CapCut profile changed")
    if capcut_runtime_identity(profile["runtime"]["requested_path"], profile["runtime"]["node_path"]) != profile["runtime"]:
        raise ValueError("CapCut runtime identity changed")
    if capcut_template_sha256(profile["template"]["path"]) != profile["template"]["sha256"]:
        raise ValueError("CapCut blank-template identity changed")
    drafts_root = Path(profile["drafts_root"]).resolve(strict=True)
    evidence_schema = _json_object(Path(__file__).resolve().parents[3] / "schemas" / "capcut-gui-evidence.schema.json", "CapCut GUI evidence schema")
    sample_variant = next(item for item in variants if item["variant_id"] == sample_variant_id)
    result = gui_results[sample_variant_id].payload
    transition_scope = capcut_transition_scope(handoff)
    if not schema_matches(result, evidence_schema):
        raise ValueError("invalid host-reported GUI evidence")
    for variant in variants:
        spec_path = (root / variant["spec_path"]).resolve(strict=True)
        check_path = (root / variant["check_path"]).resolve(strict=True)
        for path, expected_hash in ((spec_path, variant["spec_sha256"]), (check_path, variant["check_sha256"])):
            try:
                path.relative_to(root)
            except ValueError as error:
                raise ValueError("CapCut evidence path must be job-contained") from error
            if not path.is_file() or _sha256(path) != expected_hash:
                raise ValueError("CapCut spec evidence changed")
        draft = Path(variant.get("draft_path", "")).resolve(strict=True)
        expected_hash = (
            result.get("draft", {}).get("published_sha256")
            if variant["variant_id"] == sample_variant_id
            else variant.get("draft_sha256")
        )
        if (
            draft.parent != drafts_root
            or draft.name != variant["draft_name"]
            or capcut_template_sha256(draft) != expected_hash
        ):
            raise ValueError("deterministic CapCut draft changed")
        _validate_capcut_draft(draft, variant["draft_name"])

    expected_bindings = {
        name: value["element_refs"] for name, value in sample_variant["logical_tracks"].items()
    }
    draft = Path(result["draft"]["published_path"]).resolve(strict=True)
    observed = Path(result["draft"]["observed_path"])
    try:
        observed.resolve().relative_to(root / "artifacts" / "08_capcut" / "staging")
    except ValueError as error:
        raise ValueError("invalid staged CapCut evidence path") from error
    bindings = result["bindings"]
    expected_steps = [
        "open_draft", "read_initial", "screenshot_before", "caption_off", "read_caption_off",
        "caption_on", "read_caption_restored", "packaging_off", "read_packaging_off",
        "packaging_on", "read_packaging_restored", "save", "close", "reopen",
        "read_reopened", "screenshot_after",
    ]
    if (
        result["variant_id"] != sample_variant_id
        or result["app"] != profile["app"]
        or {key: result.get(key) for key in transition_scope} != transition_scope
        or draft != Path(sample_variant["draft_path"]).resolve(strict=True)
        or result["draft"]["draft_id"] != draft.name
        or observed.exists()
        or result["draft"]["published_sha256"] != capcut_template_sha256(draft)
        or bindings != {
            "spec_path": sample_variant["spec_path"], "spec_sha256": sample_variant["spec_sha256"],
            "runtime_sha256": profile["runtime"]["sha256"],
            "node_sha256": profile["runtime"]["node_sha256"],
            "template_sha256": profile["template"]["sha256"],
        }
        or [step["name"] for step in result["steps"]] != expected_steps
        or any(step["status"] != "passed" for step in result["steps"])
        or not _capcut_snapshots_match(result["snapshots"], expected_bindings)
    ):
        raise ValueError("invalid CapCut GUI evidence")
    screenshots = []
    for screenshot in result["screenshots"].values():
        path = (root / screenshot["path"]).resolve(strict=True)
        try:
            path.relative_to(root)
        except ValueError as error:
            raise ValueError("CapCut screenshot must be job-contained") from error
        if _sha256(path) != screenshot["sha256"] or not _valid_png(path):
            raise ValueError("invalid CapCut screenshot")
        screenshots.append(screenshot["path"])
    evidence_path = root / "artifacts" / "08_capcut" / "gui_evidence" / f"{sample_variant_id}.json"
    atomic_write_json(evidence_path, result)
    evidence_ref = {
        "variant_id": sample_variant_id,
        "path": evidence_path.relative_to(root).as_posix(), "sha256": _sha256(evidence_path),
    }
    for variant in variants:
        variant["status"] = "awaiting_gate_06"
    sample_variant.update(
        draft_sha256=result["draft"]["published_sha256"],
        gui_evidence_path=evidence_ref["path"], gui_evidence_sha256=evidence_ref["sha256"],
    )
    handoff.update(
        verification={
            **verification,
            "deterministic_status": "passed",
            "gui_sample_status": "passed",
            "sample_variant_id": sample_variant_id,
        },
        status="awaiting_gate_06", blocker=None,
    )
    schema = _json_object(Path(__file__).resolve().parents[3] / "schemas" / "capcut-handoff.schema.json", "CapCut handoff schema")
    if not schema_matches(handoff, schema):
        raise ValueError("CapCut handoff schema mismatch")
    atomic_write_json(handoff_path, handoff)
    review = {
        "version": "1.0", "gate_id": "gate_06", "status": "awaiting_approval",
        "handoff_sha256": _sha256(handoff_path),
        **transition_scope,
        "checks": ["six_core_tracks", "caption_toggle", "dynamic_packaging_toggle", "save_close_reopen"],
        "sample_variant_id": sample_variant_id,
        "screenshots": screenshots,
        "gui_evidence": [evidence_ref],
        "blocker": None,
    }
    review_schema = _json_object(Path(__file__).resolve().parents[3] / "schemas" / "final-review.schema.json", "final review schema")
    if not schema_matches(review, review_schema):
        raise ValueError("final review schema mismatch")
    atomic_write_json(root / "reviews" / "gate_06" / "preflight.json", review)
    return handoff


def _capcut_snapshots_match(snapshots: dict, expected: dict) -> bool:
    if not isinstance(snapshots, dict):
        return False
    caption_off = copy.deepcopy(expected); caption_off["caption_motion"] = []
    packaging_off = copy.deepcopy(expected); packaging_off["dynamic_packaging"] = []
    return (
        snapshots.get("initial") == expected
        and snapshots.get("caption_off") == caption_off
        and snapshots.get("caption_restored") == expected
        and snapshots.get("packaging_off") == packaging_off
        and snapshots.get("packaging_restored") == expected
        and snapshots.get("reopened") == expected
    )


def _validate_capcut_draft(draft: Path, expected_name: str) -> None:
    info_path, meta_path = draft / "draft_info.json", draft / "draft_meta_info.json"
    if any(path.is_symlink() or not path.is_file() for path in (info_path, meta_path)):
        raise ValueError("invalid native CapCut draft")
    info = _json_object(info_path, "native CapCut draft")
    meta = _json_object(meta_path, "native CapCut draft metadata")
    if (
        info.get("name") != expected_name
        or not isinstance(info.get("id"), str) or len(info["id"]) < 8
        or not isinstance(info.get("duration"), int) or info["duration"] <= 0
        or not isinstance(info.get("tracks"), list) or len(info["tracks"]) < 7
        or meta.get("draft_id") != info["id"]
        or meta.get("draft_name") != expected_name
        or Path(meta.get("draft_fold_path", "")).resolve() != draft
        or Path(meta.get("draft_json_file", "")).resolve() != info_path
    ):
        raise ValueError("invalid native CapCut draft")
    timeline_id = info["id"]
    timeline = draft / "Timelines" / timeline_id
    project = _json_object(draft / "Timelines" / "project.json", "native CapCut timeline project")
    layout = _json_object(draft / "timeline_layout.json", "native CapCut timeline layout")
    mirrors = (draft / "template-2.tmp", timeline / "draft_info.json", timeline / "template-2.tmp")
    mini_path = timeline / "attachment" / "patch" / "mini_draft.json"
    mini_valid = True
    if mini_path.exists():
        mini = _json_object(mini_path, "native CapCut mini draft").get("mini_draft_data", {})
        mini_draft = mini.get("draft", {})
        mini_valid = (
            mini.get("header", {}).get("draft_id") == timeline_id
            and mini_draft.get("id") == timeline_id
            and isinstance(mini_draft.get("tracks"), list)
            and len(mini_draft["tracks"]) >= 7
        )
    if (
        not timeline.is_dir() or timeline.is_symlink()
        or any(path.is_symlink() or not path.is_file() or path.read_bytes() != info_path.read_bytes() for path in mirrors)
        or project.get("id") != timeline_id
        or project.get("main_timeline_id") != timeline_id
        or [item.get("id") for item in project.get("timelines", [])] != [timeline_id]
        or [item.get("timelineIds") for item in layout.get("dockItems", [])] != [[timeline_id]]
        or not mini_valid
    ):
        raise ValueError("invalid native CapCut mirror")
    for collection in ("videos", "audios", "images"):
        for material in info.get("materials", {}).get(collection, []):
            _capcut_asset_path(draft, material.get("path", ""))


def _valid_png(path: Path) -> bool:
    try:
        data = path.read_bytes()
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            return False
        offset, width, height, seen_end = 8, 0, 0, False
        while offset + 12 <= len(data):
            length = struct.unpack(">I", data[offset:offset + 4])[0]
            kind = data[offset + 4:offset + 8]
            end = offset + 12 + length
            if end > len(data):
                return False
            payload = data[offset + 8:offset + 8 + length]
            crc = struct.unpack(">I", data[offset + 8 + length:end])[0]
            if zlib.crc32(kind + payload) & 0xFFFFFFFF != crc:
                return False
            if kind == b"IHDR" and length == 13:
                width, height = struct.unpack(">II", payload[:8])
            if kind == b"IEND":
                seen_end = end == len(data)
                break
            offset = end
        return width > 0 and height > 0 and seen_end
    except (OSError, struct.error):
        return False


def _valid_silent_wav(path: Path, duration_us: int) -> bool:
    try:
        with wave.open(str(path), "rb") as stream:
            frames, rate = stream.getnframes(), stream.getframerate()
            return (
                stream.getnchannels() == 1 and stream.getsampwidth() == 2 and rate == 8_000
                and abs(frames * 1_000_000 // rate - duration_us) <= 125
                and stream.readframes(frames).strip(b"\0") == b""
            )
    except (OSError, EOFError, wave.Error, ZeroDivisionError):
        return False


def _recover_capcut_transaction(root: Path, transaction_id: str, published: list, staged: list, reason: str) -> dict:
    """Move only paths explicitly created by this transaction into Job recovery."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]{8,128}", transaction_id):
        raise ValueError("invalid CapCut transaction id")
    root = Path(root).resolve(strict=True)
    recovery = root / "recovery" / "failed-drafts" / transaction_id
    recovery.mkdir(parents=True, exist_ok=False)
    records = []
    for category, paths in (("published", published), ("staged", staged)):
        for source in paths:
            source = Path(source)
            if not source.exists():
                continue
            target = recovery / category / source.name
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                raise ValueError("CapCut recovery target exists")
            shutil.move(str(source), str(target))
            records.append({
                "category": category, "original_path": str(source),
                "recovery_path": target.relative_to(root).as_posix(),
                "sha256": capcut_template_sha256(target),
            })
    manifest = {
        "version": "1.0", "transaction_id": transaction_id,
        "status": "recovered_failed", "reason": str(reason), "drafts": records,
    }
    atomic_write_json(recovery / "recovery.json", manifest)
    return manifest


def _compile_transaction_draft(spec_path: Path, staged_path: Path, profile: dict, staging_root: Path, planned: list) -> dict:
    """Register the exact planned path before an external compiler can create it."""
    if staged_path in planned:
        raise ValueError("duplicate staged CapCut draft plan")
    planned.append(staged_path)
    return compile_capcut_draft(spec_path, staged_path, profile, allowed_root=staging_root)


def _compile_and_validate_capcut_variants(root: Path, handoff: dict, drafts_root: Path, staging_root: Path) -> list[dict]:
    """Compile, mirror-check, publish, and hash all formal drafts without GUI work."""
    root, drafts_root, staging_root = Path(root).resolve(strict=True), Path(drafts_root).resolve(strict=True), Path(staging_root).resolve(strict=True)
    variants = handoff.get("variants", [])
    if len(variants) != 5:
        raise ValueError("formal CapCut handoff requires five variants")
    final_paths = [drafts_root / variant.get("draft_name", "") for variant in variants]
    if any(not path.name or path.parent != drafts_root or path.exists() for path in final_paths):
        raise RuntimeError("capcut_existing_draft_conflict")
    planned = []
    published = []
    root_meta = drafts_root / "root_meta_info.json"
    root_meta_existed = root_meta.is_file()
    root_meta_backup = staging_root / "capcut_root_meta_info.before"
    if root_meta_existed:
        shutil.copy2(root_meta, root_meta_backup)
    transaction_id = staging_root.name if re.fullmatch(r"[A-Za-z0-9_.-]{8,128}", staging_root.name) else f"txn_{uuid.uuid4().hex}"
    try:
        for variant, final_path in zip(variants, final_paths):
            spec_path = (root / variant.get("spec_path", "")).resolve(strict=True)
            check_path = (root / variant.get("check_path", "")).resolve(strict=True)
            for path, expected_hash in ((spec_path, variant.get("spec_sha256")), (check_path, variant.get("check_sha256"))):
                try:
                    path.relative_to(root)
                except ValueError as error:
                    raise ValueError("CapCut spec evidence path must be job-contained") from error
                if _sha256(path) != expected_hash:
                    raise ValueError("CapCut spec evidence changed")
            staged_path = staging_root / final_path.name
            _compile_transaction_draft(spec_path, staged_path, handoff["profile"], staging_root, planned)
            _validate_capcut_draft(staged_path, final_path.name)
        drafts = []
        for variant, final_path in zip(variants, final_paths):
            staged_path = staging_root / final_path.name
            os.replace(staged_path, final_path)
            published.append(final_path)
            _rebind_modern_capcut_metadata(final_path)
            _validate_capcut_draft(final_path, final_path.name)
            _register_capcut_draft(final_path, handoff["profile"])
            _validate_capcut_draft(final_path, final_path.name)
            drafts.append({
                "variant_id": variant["variant_id"], "draft_path": str(final_path),
                "draft_sha256": capcut_template_sha256(final_path),
            })
        return drafts
    except Exception as error:
        _restore_capcut_root_index(root_meta, root_meta_backup, root_meta_existed)
        _recover_capcut_transaction(root, transaction_id, published, planned, str(error))
        raise
    finally:
        root_meta_backup.unlink(missing_ok=True)


def _run_rendered_minimal_stage(root: Path) -> dict:
    """Publish the selected packaged video when native editor handoff is optional."""
    from tiktok_remix.framework import schema_matches

    job = _json_object(root / "job.json", "job")
    packaging = _json_object(root / "artifacts/07_compose/packaging.json", "packaging")
    report = _json_object(root / "artifacts/07_compose/render_report.json", "render report")
    assets = _json_object(root / "artifacts/05_assets_audio/asset_manifest.json", "asset manifest")
    selected = packaging.get("selected_variant_id")
    matches = [item for item in report.get("variants", []) if item.get("variant_id") == selected]
    if len(matches) != 1 or not isinstance(matches[0].get("hyperframes_preview"), dict):
        raise ValueError("selected packaged preview is unavailable")
    final = matches[0]["hyperframes_preview"]
    final_path = (root / final.get("path", "")).resolve(strict=True)
    try:
        final_path.relative_to(root)
    except ValueError as error:
        raise ValueError("selected packaged preview escapes job") from error
    if _sha256(final_path) != final.get("sha256"):
        raise ValueError("selected packaged preview changed")
    music_mode = job.get("extensions", {}).get("music_mode", "licensed_bgm")
    music = [item for item in assets.get("assets", []) if item.get("kind") == "music"]
    if music_mode == "licensed_bgm":
        if len(music) != 1 or music[0].get("licensed") is not True:
            raise ValueError("friendly delivery requires one licensed BGM")
        music_state = {"mode": music_mode, "status": "licensed", "asset_id": music[0].get("asset_id")}
    elif music_mode == "voice_only":
        music_state = {"mode": music_mode, "status": "explicit_voice_only", "asset_id": None}
    else:
        raise ValueError("unsupported music mode")
    delivery = {
        "version": "1.0", "mode": "rendered_minimal", "status": "awaiting_gate_06",
        "selected_variant_id": selected,
        "final_video": {"path": final_path.relative_to(root).as_posix(), "sha256": _sha256(final_path)},
        "music": music_state,
        "native_editor": {"required": False, "status": "not_run"},
    }
    schema_root = Path(__file__).resolve().parents[3] / "schemas"
    schema = _json_object(schema_root / "delivery-manifest.schema.json", "delivery manifest schema")
    if not schema_matches(delivery, schema):
        raise ValueError("delivery manifest schema mismatch")
    artifact_dir = root / "artifacts/08_capcut"
    schema_dir = artifact_dir / "schemas"
    schema_dir.mkdir(parents=True, exist_ok=True)
    delivery_path = artifact_dir / "delivery.json"
    schema_path = schema_dir / "delivery-manifest.schema.json"
    atomic_write_json(delivery_path, delivery)
    atomic_write_json(schema_path, schema)
    outputs = [{
        "artifact_id": "rendered_delivery", "revision": 1,
        "path": delivery_path.relative_to(root).as_posix(), "sha256": _sha256(delivery_path),
    }]
    validation_path = root / "reviews/gate_06/08_capcut_final.validation.json"
    atomic_write_json(validation_path, {
        "stage_id": "08_capcut_final", "status": "passed", "outputs": [
            {"path": outputs[0]["path"], "sha256": outputs[0]["sha256"],
             "schema_path": schema_path.relative_to(root).as_posix(), "schema_sha256": _sha256(schema_path),
             "media": "not_applicable"},
        ],
    })
    return {
        "status": "completed", "outputs": outputs,
        "validation": {"status": "passed", "report_path": validation_path.relative_to(root).as_posix(),
                       "report_sha256": _sha256(validation_path)},
    }


def run_capcut_stage(job_dir: Path, computer_use=None) -> dict:
    """Finish Stage 8 only after current native GUI evidence exists."""
    from .framework import schema_matches

    root = Path(job_dir).resolve(strict=True)
    job = _json_object(root / "job.json", "job")
    if job.get("extensions", {}).get("delivery_mode") == "rendered_minimal":
        return _run_rendered_minimal_stage(root)
    handoff_path = root / "artifacts" / "08_capcut" / "handoff.json"
    try:
        handoff = _json_object(handoff_path, "CapCut handoff")
    except ValueError:
        handoff = prepare_capcut_handoff(root)
    if handoff.get("status") != "awaiting_gate_06" and computer_use is not None:
        _execute_capcut_native_pipeline(root, computer_use)
        handoff = _json_object(handoff_path, "CapCut handoff")
    if handoff.get("status") != "awaiting_gate_06":
        reason = handoff.get("blocker") or "capcut_native_gui_evidence_required"
        raise RuntimeError(reason)
    schema_root = Path(__file__).resolve().parents[3] / "schemas"
    handoff_schema = _json_object(schema_root / "capcut-handoff.schema.json", "CapCut handoff schema")
    evidence_schema = _json_object(schema_root / "capcut-gui-evidence.schema.json", "CapCut GUI evidence schema")
    if not schema_matches(handoff, handoff_schema):
        raise RuntimeError("capcut_native_gui_evidence_changed")
    transition_scope = capcut_transition_scope(handoff)
    profile = handoff["profile"]
    if capcut_runtime_identity(profile["runtime"]["requested_path"], profile["runtime"]["node_path"]) != profile["runtime"]:
        raise RuntimeError("capcut_native_gui_evidence_changed")
    if capcut_template_sha256(profile["template"]["path"]) != profile["template"]["sha256"]:
        raise RuntimeError("capcut_native_gui_evidence_changed")
    placeholder_path = (root / handoff["sfx_placeholder"]["file"]).resolve(strict=True)
    if (
        _sha256(placeholder_path) != handoff["sfx_placeholder"]["sha256"]
        or not _valid_silent_wav(placeholder_path, handoff["sfx_placeholder"]["duration_us"])
    ):
        raise RuntimeError("capcut_sfx_placeholder_changed")
    gui_files, screenshot_files = [], []
    for variant in handoff.get("variants", []):
        draft = Path(variant.get("draft_path", ""))
        evidence_path = (root / variant.get("gui_evidence_path", "")).resolve(strict=True)
        try:
            evidence_path.relative_to(root)
        except ValueError as error:
            raise RuntimeError("capcut_native_gui_evidence_changed") from error
        evidence = _json_object(evidence_path, "CapCut GUI evidence")
        expected_bindings = {name: value["element_refs"] for name, value in variant["logical_tracks"].items()}
        if (
            variant.get("status") != "awaiting_gate_06"
            or capcut_template_sha256(draft) != variant.get("draft_sha256")
            or _sha256(evidence_path) != variant.get("gui_evidence_sha256")
            or not schema_matches(evidence, evidence_schema)
            or evidence.get("variant_id") != variant.get("variant_id")
            or {key: evidence.get(key) for key in transition_scope} != transition_scope
            or evidence.get("draft", {}).get("published_sha256") != variant.get("draft_sha256")
            or not _capcut_snapshots_match(evidence.get("snapshots"), expected_bindings)
        ):
            raise RuntimeError("capcut_native_draft_evidence_changed")
        _validate_capcut_draft(draft, variant["draft_name"])
        gui_files.append(evidence_path)
        for screenshot in evidence["screenshots"].values():
            screenshot_path = (root / screenshot["path"]).resolve(strict=True)
            try:
                screenshot_path.relative_to(root)
            except ValueError as error:
                raise RuntimeError("capcut_native_gui_evidence_changed") from error
            if _sha256(screenshot_path) != screenshot["sha256"] or not _valid_png(screenshot_path):
                raise RuntimeError("capcut_native_gui_evidence_changed")
            screenshot_files.append(screenshot_path)
    review_path = root / "reviews" / "gate_06" / "preflight.json"
    review = _json_object(review_path, "final review")
    if (
        review.get("status") != "awaiting_approval"
        or review.get("handoff_sha256") != _sha256(handoff_path)
        or {key: review.get(key) for key in transition_scope} != transition_scope
    ):
        raise RuntimeError("capcut_native_gui_evidence_changed")

    artifact_dir = root / "artifacts" / "08_capcut"
    schema_dir = artifact_dir / "schemas"
    schema_dir.mkdir(parents=True, exist_ok=True)
    schemas = {}
    for name in ("capcut-handoff.schema.json", "capcut-gui-evidence.schema.json", "final-review.schema.json"):
        source = schema_root / name
        payload = _json_object(source, name)
        atomic_write_json(schema_dir / name, payload)
        schemas[name] = payload
    if not schema_matches(handoff, schemas["capcut-handoff.schema.json"]):
        raise ValueError("CapCut handoff schema mismatch")
    if not schema_matches(review, schemas["final-review.schema.json"]):
        raise ValueError("final review schema mismatch")
    final_review_path = artifact_dir / "final_review.json"
    atomic_write_json(final_review_path, review)
    outputs = [
        {"artifact_id": "capcut_handoff", "revision": handoff["revision"], "path": "artifacts/08_capcut/handoff.json", "sha256": _sha256(handoff_path)},
        {"artifact_id": "final_review", "revision": handoff["revision"], "path": "artifacts/08_capcut/final_review.json", "sha256": _sha256(final_review_path)},
        {"artifact_id": "sfx_placeholder", "revision": handoff["revision"], "path": placeholder_path.relative_to(root).as_posix(), "sha256": _sha256(placeholder_path)},
    ]
    outputs.extend({"artifact_id": f"gui_evidence_{index:03d}", "revision": handoff["revision"], "path": path.relative_to(root).as_posix(), "sha256": _sha256(path)} for index, path in enumerate(gui_files, 1))
    outputs.extend({"artifact_id": f"capcut_screenshot_{index:03d}", "revision": handoff["revision"], "path": path.relative_to(root).as_posix(), "sha256": _sha256(path)} for index, path in enumerate(screenshot_files, 1))
    evidence = []
    for output in outputs:
        item = {"path": output["path"], "sha256": output["sha256"]}
        schema_name = (
            "capcut-handoff.schema.json" if output["artifact_id"] == "capcut_handoff"
            else "final-review.schema.json" if output["artifact_id"] == "final_review"
            else "capcut-gui-evidence.schema.json" if output["artifact_id"].startswith("gui_evidence_")
            else None
        )
        if schema_name:
            schema_path = schema_dir / schema_name
            item.update(schema_path=schema_path.relative_to(root).as_posix(), schema_sha256=_sha256(schema_path), media="not_applicable")
        else:
            item["media"] = "passed"
        evidence.append(item)
    validation_path = root / "reviews" / "gate_06" / "08_capcut_final.validation.json"
    atomic_write_json(validation_path, {"stage_id": "08_capcut_final", "status": "passed", "outputs": evidence})
    return {
        "status": "completed", "outputs": outputs,
        "validation": {"status": "passed", "report_path": validation_path.relative_to(root).as_posix(), "report_sha256": _sha256(validation_path)},
    }


def _write_capcut_gui_sample_failure(root: Path, handoff: dict, sample_variant_id: str, failure: dict) -> dict:
    """Persist a truthful GUI-only failure without touching deterministic drafts."""
    from .framework import schema_matches

    for variant in handoff["variants"]:
        variant.update(gui_evidence_path=None, gui_evidence_sha256=None, status="deferred")
    handoff.update(
        verification={
            **handoff["verification"], "deterministic_status": "passed",
            "gui_sample_status": failure["status"], "sample_variant_id": sample_variant_id,
        },
        status=failure["status"], blocker=failure["reason"],
    )
    handoff_path = root / "artifacts" / "08_capcut" / "handoff.json"
    handoff_schema = _json_object(Path(__file__).resolve().parents[3] / "schemas" / "capcut-handoff.schema.json", "CapCut handoff schema")
    if not schema_matches(handoff, handoff_schema):
        raise ValueError("CapCut handoff schema mismatch")
    atomic_write_json(handoff_path, handoff)
    review = {
        "version": "1.0", "gate_id": "gate_06", "status": failure["status"],
        "handoff_sha256": _sha256(handoff_path), "checks": ["six_core_tracks"],
        **capcut_transition_scope(handoff),
        "sample_variant_id": sample_variant_id, "screenshots": [], "gui_evidence": [],
        "gui_error": failure["error"], "gui_error_code": failure.get("error_code"),
        "gui_attempts": failure.get("attempts", 1), "gui_error_ref": None,
        "blocker": failure["reason"],
    }
    review_schema = _json_object(Path(__file__).resolve().parents[3] / "schemas" / "final-review.schema.json", "final review schema")
    if not schema_matches(review, review_schema):
        raise ValueError("final review schema mismatch")
    atomic_write_json(root / "reviews" / "gate_06" / "preflight.json", review)
    return {"status": failure["status"], "sample_variant_id": sample_variant_id, **{key: failure[key] for key in ("reason", "error")}}


def _run_capcut_gui_sample(root: Path, computer_use, variant_id: str = "version_003", *, lock_held: bool = False) -> dict:
    """Run one reversible GUI sample; channel failures never roll back five drafts."""
    from .capcut_ui import capcut_operation_lock, classify_capcut_gui_error, verify_capcut_draft

    root = Path(root).resolve(strict=True)
    handoff_path = root / "artifacts" / "08_capcut" / "handoff.json"
    handoff = copy.deepcopy(_json_object(handoff_path, "CapCut handoff"))
    variants = handoff.get("variants", [])
    sample = next((item for item in variants if item.get("variant_id") == variant_id), None)
    if (
        len(variants) != 5 or sample is None
        or handoff.get("verification", {}).get("deterministic_status") != "passed"
        or variant_id != handoff.get("verification", {}).get("sample_variant_id")
    ):
        raise ValueError("invalid CapCut GUI sample target")

    driver = None
    sample_root = observed = backup = None
    published = Path(sample["draft_path"]).resolve(strict=True)

    def restore_published() -> None:
        if not backup.is_dir():
            return
        failed = sample_root / "failed_gui_state"
        if published.exists():
            os.replace(published, failed)
        os.replace(backup, published)
        if failed.exists():
            shutil.rmtree(failed)

    def run() -> dict:
        nonlocal driver
        if (
            getattr(computer_use, "provider", None) != "openai_computer_use"
            or getattr(computer_use, "tool_identity", None) != "computer-use-client.mjs@1.0.1000550"
        ):
            raise RuntimeError("computer_use_host_adapter_required")
        profile = handoff["profile"]
        state = computer_use.preflight(profile)
        if not isinstance(state, dict) or state.get("screen_unlocked") is not True:
            raise RuntimeError("screen_locked: Computer Use host reported a locked Mac")
        if state.get("app_version") != profile["app"]["version"]:
            raise RuntimeError("capcut_version_changed")
        if state.get("unknown_dialog") is not None:
            raise RuntimeError("unknown_dialog")
        if state.get("focused_app") != profile["app"]["bundle_id"]:
            raise RuntimeError("capcut_focus_changed")
        from .capcut_ui import write_capcut_gui_calibration
        write_capcut_gui_calibration(root, profile, state)
        if capcut_template_sha256(published) != sample["draft_sha256"]:
            raise RuntimeError("deterministic CapCut draft changed")
        sample_root.mkdir(parents=True, exist_ok=False)
        shutil.copytree(published, observed)
        shutil.copytree(published, backup)
        driver = computer_use.driver_for(variant_id, observed, root, gui_path=published)
        expected = {name: value["element_refs"] for name, value in sample["logical_tracks"].items()}
        transition_scope = capcut_transition_scope(handoff)
        result = verify_capcut_draft(
            observed, profile["app"]["version"], driver,
            root / "state" / "locks" / "capcut-gui.lock", expected,
            {
                "job_root": str(root), "variant_id": variant_id,
                "spec_path": sample["spec_path"], "spec_sha256": sample["spec_sha256"],
                "runtime_sha256": profile["runtime"]["sha256"],
                "node_sha256": profile["runtime"]["node_sha256"],
                "template_sha256": profile["template"]["sha256"],
                "app_bundle_id": profile["app"]["bundle_id"],
                "published_path": str(published),
                **transition_scope,
            },
            lock_held=True,
        )
        driver.finish()
        driver = None
        os.replace(observed, sample_root / "observed_backup")
        result = result.with_published_sha256(capcut_template_sha256(published))
        finalized = finalize_capcut_handoff(root, {variant_id: result})
        shutil.rmtree(sample_root)
        return {
            "status": "passed", "sample_variant_id": variant_id,
            "evidence_path": next(item["gui_evidence_path"] for item in finalized["variants"] if item["variant_id"] == variant_id),
        }

    from .capcut_ui import capcut_gui_error_code
    retryable = {"window_not_found", "coordinate_channel_unavailable"}
    for attempt in range(1, 3):
        sample_root = root / "artifacts" / "08_capcut" / "staging" / f"gui_sample_{uuid.uuid4().hex}"
        observed = sample_root / sample["draft_name"]
        backup = sample_root / "published_backup"
        driver = None
        try:
            if lock_held:
                return run()
            with capcut_operation_lock(root / "state" / "locks" / "capcut-gui.lock"):
                return run()
        except Exception as error:
            if driver is not None:
                try:
                    driver.finish()
                except Exception:
                    pass
            restore_published()
            shutil.rmtree(sample_root, ignore_errors=True)
            failure = classify_capcut_gui_error(error)
            failure["error_code"] = capcut_gui_error_code(error)
            failure["attempts"] = attempt
            if attempt < 2 and failure["error_code"] in retryable:
                continue
            return _write_capcut_gui_sample_failure(root, handoff, variant_id, failure)


def _execute_capcut_native_pipeline(root: Path, computer_use) -> dict:
    """Publish five deterministic drafts, then sample one through Computer Use."""
    from .capcut_ui import capcut_operation_lock

    profile = _json_object(root / "templates" / "capcut.json", "CapCut profile")
    drafts_root = Path(profile["drafts_root"]).resolve(strict=True)
    lock_path = root / "state" / "locks" / "capcut-gui.lock"
    transaction_id = f"txn_{uuid.uuid4().hex}"
    staging_root = root / "artifacts" / "08_capcut" / "staging" / transaction_id
    staging_root.mkdir(parents=True, exist_ok=False)
    root_meta = drafts_root / "root_meta_info.json"
    root_meta_existed = root_meta.is_file()
    root_meta_backup = staging_root / "capcut_root_meta_info.pre_remove"
    if root_meta_existed:
        shutil.copy2(root_meta, root_meta_backup)
    handoff = prepare_capcut_handoff(root)
    try:
        with capcut_operation_lock(lock_path):
            _remove_capcut_root_entries(root_meta, {variant["draft_name"] for variant in handoff.get("variants", [])})
            drafts = _compile_and_validate_capcut_variants(root, handoff, drafts_root, staging_root)
            for variant, draft in zip(handoff["variants"], drafts):
                variant.update(**draft, status="deferred")
            handoff.update(
                verification={
                    **handoff["verification"], "deterministic_status": "passed",
                    "gui_sample_status": "deferred",
                },
                status="deferred", blocker="computer_use_window_channel_unavailable",
            )
            atomic_write_json(root / "artifacts" / "08_capcut" / "handoff.json", handoff)
            return _run_capcut_gui_sample(root, computer_use, handoff["verification"]["sample_variant_id"], lock_held=True)
    except Exception:
        if root_meta_backup.is_file():
            _restore_capcut_root_index(root_meta, root_meta_backup, root_meta_existed)
        raise
    finally:
        root_meta_backup.unlink(missing_ok=True)


def _register_capcut_draft(draft: Path, profile: dict) -> None:
    if (draft / "draft_info.json").is_file() and not (draft / "draft_content.json").exists():
        return
    runtime = profile["runtime"]
    result = subprocess.run(
        [runtime["requested_path"], "register", str(draft), "--apply"],
        capture_output=True, text=True, timeout=CHECK_TIMEOUT, check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "CapCut draft registration failed")


def _restore_capcut_root_index(path: Path, backup: Path, existed: bool) -> None:
    if existed:
        if not backup.is_file():
            raise RuntimeError("missing CapCut root index backup")
        temporary = path.with_name(f".{path.name}.rollback")
        shutil.copy2(backup, temporary)
        os.replace(temporary, path)
    elif path.exists():
        path.unlink()


def _remove_capcut_root_entries(path: Path, draft_names: set[str]) -> None:
    if not path.is_file() or not draft_names:
        return
    payload = _json_object(path, "CapCut root index")
    entries = payload.get("all_draft_store")
    if not isinstance(entries, list):
        raise RuntimeError("invalid CapCut root index")
    payload["all_draft_store"] = [
        item for item in entries
        if not isinstance(item, dict) or item.get("draft_name") not in draft_names
    ]
    atomic_write_json(path, payload)


def _write_json(path: Path, payload: dict) -> None:
    atomic_write_json(path, payload)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _seconds(value: int) -> float:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("timeline time must be a non-negative integer microseconds")
    return value / 1_000_000


def _inside(path: Path, root: Path) -> Path:
    try:
        return path.resolve().relative_to(root.resolve())
    except ValueError as error:
        raise ValueError(f"media path outside media root: {path}") from error


def _media_path(
    source_id: str,
    media_root: Path,
    *,
    kind: Optional[str] = None,
    source_fingerprint: Optional[str] = None,
) -> str:
    if not isinstance(source_id, str) or not source_id:
        raise ValueError("missing media source")
    source = Path(source_id)
    candidate = source
    if not source.is_absolute():
        candidate = media_root / candidate
    if not candidate.is_file() and not source.is_absolute():
        try:
            materials = json.loads((media_root / "materials" / "materials.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            materials = {}
        clip = next(
            (item for item in materials.get("clips", []) if item.get("clip_id") == source_id),
            None,
        )
        if isinstance(clip, dict) and isinstance(clip.get("file"), str):
            candidate = media_root / clip["file"]
    try:
        relative = _inside(candidate, media_root)
        outside_error = None
    except ValueError as error:
        relative = None
        outside_error = error
    if not candidate.is_file():
        if outside_error is not None:
            raise outside_error
        raise ValueError(f"missing media: {source_id}")
    if kind == "music":
        try:
            music = json.loads(
                (media_root / "audio" / "music_plan.json").read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            music = {}
        candidate_path = candidate.resolve()

        def _variant_file_matches(item_path: str) -> bool:
            try:
                item_candidate = Path(item_path)
                if item_candidate.is_absolute():
                    return item_candidate.resolve() == candidate_path
                return (media_root / item_candidate).resolve() == candidate_path
            except OSError:
                return False
        variant = next(
            (
                item for item in music.get("variants", [])
                if isinstance(item, dict) and _variant_file_matches(str(item.get("file")))
            ),
            None,
        )
        declared_hash = _sha256(candidate)
        plan_matches = (
            variant is not None
            and declared_hash == variant.get("sha256") == source_fingerprint
        )
        binding_matches = False
        if relative is not None:
            for parent in candidate_path.parents:
                if not parent.is_relative_to(media_root.resolve()):
                    break
                binding_path = parent / "audio-binding.json"
                if binding_path.is_file():
                    try:
                        binding = json.loads(binding_path.read_text(encoding="utf-8"))
                        track = binding.get("music_track", {})
                        bound_source = Path(track.get("source", ""))
                        binding_matches = (
                            binding.get("status") == "ready"
                            and not bound_source.is_absolute()
                            and (parent / bound_source).resolve() == candidate_path
                            and declared_hash == track.get("sha256") == source_fingerprint
                        )
                    except (OSError, json.JSONDecodeError, AttributeError, TypeError):
                        binding_matches = False
                    break
        if not plan_matches and not binding_matches:
            if outside_error is not None:
                raise outside_error
            raise ValueError(f"music integrity mismatch: {source_id}")
    if outside_error is not None:
        if kind != "music" or not source.is_absolute():
            raise outside_error
        return str(candidate.resolve())
    return relative.as_posix()


def _item(segment: dict, path: Optional[str] = None, text: Optional[str] = None) -> dict:
    source_range = segment.get("source_range", {})
    timeline_range = segment.get("timeline_range", {})
    start = _seconds(timeline_range.get("start_us"))
    end = _seconds(timeline_range.get("end_us"))
    source_start = _seconds(source_range.get("start_us"))
    source_end = _seconds(source_range.get("end_us"))
    if end <= start or source_end <= source_start:
        raise ValueError("timeline segment must have positive duration")
    transform = segment.get("transform", {})
    scale_x, scale_y = transform.get("scale_x"), transform.get("scale_y")
    if not isinstance(scale_x, (int, float)) or isinstance(scale_x, bool) or scale_x != scale_y:
        raise ValueError("non-uniform transform is not supported by CapCut handoff")
    values = {
        "start": start,
        "duration": end - start,
        "sourceStart": source_start,
        "volume": float(segment.get("volume", 1)),
        "scale": float(scale_x),
        "rotation": float(transform.get("rotation_deg", 0)),
        "x": float(transform.get("x", 0)),
        "y": float(transform.get("y", 0)),
    }
    if path is not None:
        values["path"] = path
    if text is not None:
        values["text"] = text
    return values


def capcut_compile_spec(timeline: dict, media_root: Path) -> dict:
    """Translate one canonical timeline into the documented capcut-cli spec."""
    media_root = Path(media_root)
    if not media_root.is_dir():
        raise ValueError(f"media root not found: {media_root}")
    canvas = timeline.get("canvas", {})
    width, height = canvas.get("width"), canvas.get("height")
    if not isinstance(width, int) or not isinstance(height, int) or width < 1 or height < 1:
        raise ValueError("timeline canvas is invalid")
    tracks, operations = [], []
    caption_segments = []
    for track in timeline.get("tracks", []):
        kind, track_id = track.get("type"), track.get("track_id", "track")
        segments = track.get("segments", [])
        if kind in {"video", "voice", "music"}:
            items = [
                _item(
                    segment,
                    _media_path(
                        segment.get("provenance", {}).get("source_id"),
                        media_root,
                        kind=kind,
                        source_fingerprint=segment.get("provenance", {}).get(
                            "source_fingerprint"
                        ),
                    ),
                )
                for segment in segments
            ]
            tracks.append({"type": "video" if kind == "video" else "audio", "name": track_id, "items": items})
        elif kind == "text":
            items = [
                _item(segment, text=str(segment.get("text", segment.get("provenance", {}).get("source_id", ""))))
                for segment in segments
            ]
            tracks.append({"type": "text", "name": track_id, "items": items})
        elif kind == "caption":
            caption_segments.extend(segments)
        else:
            raise ValueError(f"unsupported timeline track: {kind}")
    if caption_segments:
        for segment in caption_segments:
            path = _media_path(segment.get("provenance", {}).get("source_id"), media_root)
            if not path.lower().endswith(".srt"):
                raise ValueError("caption source must be an SRT file")
            operation = {"op": "captions", "path": path}
            offset = _seconds(segment["timeline_range"]["start_us"])
            if offset:
                operation["timeOffset"] = offset
            operations.append(operation)
    else:
        operations.append({"op": "captions", "path": _media_path("audio/captions.srt", media_root)})
    return {
        "name": f"capcut_{timeline.get('video_id', 'version')}",
        "width": width,
        "height": height,
        "fps": canvas.get("fps", 30),
        "ratio": f"{width // math.gcd(width, height)}:{height // math.gcd(width, height)}",
        "tracks": tracks,
        "operations": operations,
    }


def _json_object(path: Path, label: str) -> dict:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid {label}") from error
    if not isinstance(value, dict):
        raise ValueError(f"invalid {label}")
    return value


def _profile_from_template(template_dir: Optional[Path]) -> dict:
    if template_dir is None:
        raise ValueError("CapCut template directory is required")
    template_dir = _template_directory(Path(template_dir))
    profile_path = template_dir / "capcut-profile.json"
    if profile_path.is_symlink() or not profile_path.is_file():
        raise ValueError("invalid CapCut profile")
    return _json_object(profile_path, "CapCut profile")


def validate_packaging_profiles(
    registry_path: Path, template_dir: Optional[Path], profile_path: Optional[Path],
) -> dict:
    """Reject mismatched V2 profile identities before dispatching any version."""
    registry = load_capability_registry(Path(registry_path))
    capcut = _profile_from_template(template_dir)
    if profile_path is None:
        raise ValueError("JianYing profile is required")
    jianying = _json_object(Path(profile_path), "JianYing profile")
    capcut_target = registry["targets"]["capcut"]
    jianying_target = registry["targets"]["jianying"]
    if (
        capcut.get("profile_id") != capcut_target["profile_id"]
        or capcut.get("template_sha256") != capcut_target["template_sha256"]
    ):
        raise ValueError("CapCut profile does not match capability registry")
    if (
        jianying.get("profile_id") != jianying_target["profile_id"]
        or jianying.get("executable_version") != jianying_target["app"]["version"]
    ):
        raise ValueError("JianYing profile does not match capability registry")
    verify_capcut_profile(capcut)
    verify_jianying_profile(jianying)
    return registry


def packaging_profile_bindings(
    registry: dict, template_dir: Optional[Path], profile_path: Optional[Path],
) -> dict:
    """Return canonical, version-locked profile identities after validation."""
    capcut = _profile_from_template(template_dir)
    if profile_path is None:
        raise ValueError("JianYing profile is required")
    jianying = _json_object(Path(profile_path), "JianYing profile")
    verify_capcut_profile(capcut)
    verify_jianying_profile(jianying)
    capcut_target = registry["targets"]["capcut"]
    jianying_target = registry["targets"]["jianying"]
    if (
        capcut["profile_id"] != capcut_target["profile_id"]
        or capcut["app_version"] != capcut_target["app"]["version"]
        or capcut["adapter_version"] != capcut_target["adapter"]["version"]
        or capcut["template_sha256"] != capcut_target["template_sha256"]
        or capcut["capabilities"] != capcut_target["capabilities"]
    ):
        raise ValueError("CapCut profile does not match capability registry")
    if (
        jianying["profile_id"] != jianying_target["profile_id"]
        or jianying["executable_version"] != jianying_target["app"]["version"]
        or jianying["capabilities"] != jianying_target["capabilities"]
    ):
        raise ValueError("JianYing profile does not match capability registry")
    return {
        "capcut": {
            "profile_sha256": hashlib.sha256(json.dumps(
                capcut, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")).hexdigest(),
            "template_sha256": capcut["template_sha256"],
            "app_version": capcut["app_version"],
            "adapter_version": capcut["adapter_version"],
            "native_mappings": capcut["mappings"],
            "evidence_hashes": capcut["evidence"],
        },
        "jianying": {
            "profile_sha256": jianying["profile_sha256"],
            "executable_sha256": jianying["executable_sha256"],
            "executable_version": jianying["executable_version"],
            "native_mappings": jianying["native_mappings"],
            "evidence_hashes": jianying["evidence"],
        },
    }


def capcut_native_evidence_matches(
    version_dir: Path, job_dir: Path, registry: dict, template_dir: Optional[Path],
) -> bool:
    """Reject persisted claims until a trusted production runner exists."""
    return False


def _contained_execution_file(output_dir: Path, value) -> Optional[Path]:
    try:
        candidate = Path(value)
        if candidate.is_symlink():
            return None
        resolved = candidate.resolve(strict=True)
        if not resolved.is_file() or resolved.parent != output_dir:
            return None
        return resolved
    except (OSError, TypeError):
        return None


def _capcut_execution_details(
    spec: dict, output_dir: Path, execution,
) -> Optional[dict]:
    if not isinstance(execution, dict) or set(execution) != {
        "draft_path", "element_readback", "save_reopen", "alpha_export",
    }:
        return None
    draft = _contained_execution_file(
        output_dir, execution["draft_path"],
    )
    expected_readback = {
        "items": spec["items"],
        "operations": spec["operations"],
    }
    save_reopen = execution["save_reopen"]
    if (
        draft is None
        or execution["element_readback"] != expected_readback
        or not isinstance(save_reopen, dict)
        or set(save_reopen) != {
            "saved", "closed", "reopened", "readback",
            "mutation_requests", "mutation_saved", "mutation_closed",
            "mutation_reopened", "mutation_readback",
        }
        or any(
            save_reopen[name] is not True
            for name in (
                "saved", "closed", "reopened", "mutation_saved",
                "mutation_closed", "mutation_reopened",
            )
        )
        or save_reopen["readback"] != expected_readback
        or not isinstance(save_reopen["mutation_requests"], list)
        or not save_reopen["mutation_requests"]
        or save_reopen["mutation_readback"]
        != save_reopen["mutation_requests"]
        or any(
            not isinstance(mutation, dict)
            or set(mutation) != {
                "ref", "property", "before", "after",
            }
            or mutation["before"] == mutation["after"]
            for mutation in save_reopen["mutation_requests"]
        )
    ):
        return None
    alpha_required = any(
        operation.get("requires_export_verification") is True
        for operation in spec["operations"]
    )
    alpha = execution["alpha_export"]
    if alpha_required:
        if not isinstance(alpha, dict) or set(alpha) != {"path", "sha256"}:
            return None
        output = _contained_execution_file(output_dir, alpha["path"])
        if (
            output is None
            or not isinstance(alpha["sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", alpha["sha256"])
            or _sha256(output) != alpha["sha256"]
        ):
            return None
    elif alpha is not None:
        return None
    return {
        "draft_path": str(draft),
        "draft_sha256": _sha256(draft),
        "element_readback": execution["element_readback"],
        "save_reopen": save_reopen,
        "alpha_export": alpha,
    }


def run_capcut_packaging(
    version_dir: Path,
    job_dir: Path,
    registry: dict,
    template_dir: Optional[Path],
    executor=None,
) -> dict:
    """Execute a V2 spec and derive evidence from native structured readback."""
    version_dir, job_dir = Path(version_dir), Path(job_dir)
    profile = _profile_from_template(template_dir)
    verify_capcut_profile(profile)
    target = registry["targets"]["capcut"]
    if (
        profile["profile_id"] != target["profile_id"]
        or profile["template_sha256"] != target["template_sha256"]
    ):
        raise ValueError("CapCut profile does not match capability registry")
    packaged = _json_object(version_dir / "timeline.packaged.json", "packaged timeline")
    output_dir = _trusted_directory(version_dir, "capcut", create=True)
    spec_path = output_dir / "packaging-spec.json"
    evidence_path = output_dir / "native_evidence.json"
    if spec_path.is_symlink() or evidence_path.is_symlink():
        raise ValueError("unsafe CapCut output")
    spec = capcut_packaging_spec(packaged, job_dir, profile)
    atomic_write_json(spec_path, spec)
    if executor is None:
        evidence = {
            "status": "blocked",
            "reason": "native_executor_required",
            "profile_id": profile["profile_id"],
            "template_sha256": profile["template_sha256"],
            "spec_sha256": _sha256(spec_path),
        }
        atomic_write_json(evidence_path, evidence)
        return {
            "status": "blocked",
            "spec_path": str(spec_path),
            "evidence": evidence,
        }
    execution = executor.execute(spec, output_dir)
    details = _capcut_execution_details(spec, output_dir, execution)
    status = "unverified"
    evidence = {
        "status": status,
        "reason": (
            "native_executor_unverified"
            if details is not None else "structured_readback_invalid"
        ),
        "profile_id": profile["profile_id"],
        "template_sha256": profile["template_sha256"],
        "spec_sha256": _sha256(spec_path),
        **(details or {
            "draft_path": None,
            "draft_sha256": None,
            "element_readback": execution.get("element_readback")
            if isinstance(execution, dict) else None,
            "save_reopen": execution.get("save_reopen")
            if isinstance(execution, dict) else None,
            "alpha_export": execution.get("alpha_export")
            if isinstance(execution, dict) else None,
        }),
    }
    atomic_write_json(evidence_path, evidence)
    return {
        "status": status,
        "spec_path": str(spec_path),
        "evidence": evidence,
    }


def run_jianying_packaging(
    version_dir: Path,
    job_dir: Path,
    registry: dict,
    profile_path: Optional[Path],
    backend=None,
) -> dict:
    """Dispatch every manifest operation and derive two-reopen evidence."""
    if profile_path is None:
        raise ValueError("JianYing profile is required")
    version_dir, job_dir = Path(version_dir), Path(job_dir)
    profile_path = Path(profile_path)
    if profile_path.is_symlink() or not profile_path.is_file():
        raise ValueError("invalid JianYing profile")
    profile = _json_object(profile_path, "JianYing profile")
    verify_jianying_profile(profile)
    target = registry["targets"]["jianying"]
    if (
        profile["profile_id"] != target["profile_id"]
        or profile["executable_version"] != target["app"]["version"]
    ):
        raise ValueError("JianYing profile does not match capability registry")
    packaged = _json_object(version_dir / "timeline.packaged.json", "packaged timeline")
    output_dir = _trusted_directory(version_dir, "jianying", create=True)
    manifest_path = output_dir / "packaging-manifest.json"
    evidence_path = output_dir / "native_evidence.json"
    if manifest_path.is_symlink() or evidence_path.is_symlink():
        raise ValueError("unsafe JianYing output")
    manifest = jianying_packaging_manifest(packaged, job_dir, profile)
    atomic_write_json(manifest_path, manifest)
    if backend is None:
        evidence = {
            "status": "blocked",
            "reason": "native_backend_required",
        }
        atomic_write_json(evidence_path, evidence)
        return {
            "status": "blocked",
            "manifest_path": str(manifest_path),
            "evidence": evidence,
        }
    dispatch = {
        "text": backend.create_text,
        "caption": backend.apply_caption_style,
        "image": backend.import_image,
        "keyframe": backend.apply_keyframes,
        "speed": backend.set_speed,
        "transition": backend.apply_transition,
        "effect": backend.apply_effect,
        "audio-fade": backend.apply_audio_fade,
    }
    for operation in manifest["operations"]:
        dispatch[operation["operation_class"]](operation)
    initial = backend.read_packaging_properties()
    first_save = backend.save()
    first_exit = backend.close_application()
    backend.launch_application()
    first_reopen = backend.read_packaging_properties()
    for mutation in manifest["expected_mutations"]:
        backend.apply_mutation(mutation)
    second_save = backend.save()
    second_exit = backend.close_application()
    backend.launch_application()
    second_reopen = backend.read_packaging_properties()
    snapshot = {
        "executable_sha256": manifest["executable_sha256"],
        "profile_sha256": manifest["profile_sha256"],
        "manifest_sha256": manifest["manifest_sha256"],
        "initial_readback": initial,
        "first_save": first_save,
        "first_exit": first_exit,
        "first_reopen_readback": first_reopen,
        "mutation_requests": copy.deepcopy(
            manifest["expected_mutations"],
        ),
        "second_save": second_save,
        "second_exit": second_exit,
        "second_reopen_readback": second_reopen,
    }
    valid = packaging_snapshot_matches(manifest, snapshot)
    status = "unverified"
    evidence = {
        "status": status,
        "snapshot": snapshot,
        "reason": (
            "native_backend_unverified"
            if valid else "structured_readback_invalid"
        ),
    }
    atomic_write_json(evidence_path, evidence)
    return {
        "status": status,
        "manifest_path": str(manifest_path),
        "evidence": evidence,
    }


def jianying_native_evidence_matches(
    version_dir: Path, job_dir: Path, registry: dict, profile_path: Optional[Path],
) -> bool:
    """Reject persisted claims until a trusted production runner exists."""
    return False


def _run(command: tuple[str, ...], args: list[str], stage: str, timeout: int) -> dict:
    argv = [*command, *args]
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
        stdout, stderr, returncode = result.stdout, result.stderr, result.returncode
    except subprocess.TimeoutExpired as error:
        stdout, stderr, returncode = error.stdout or "", f"timeout after {timeout}s", None
    except OSError as error:
        stdout, stderr, returncode = "", str(error), None
    try:
        parsed = json.loads(stdout) if stdout else None
    except json.JSONDecodeError:
        parsed = None
    return {"stage": stage, "argv": argv, "returncode": returncode, "stdout": stdout, "stderr": stderr, "json": parsed}


def _stage_ok(record: dict) -> bool:
    evidence = record.get("json")
    return (
        record.get("returncode") == 0
        and isinstance(evidence, dict)
        and evidence.get("ok") is True
    )


def _capcut_drafts_root(record: dict) -> Optional[Path]:
    if not _stage_ok(record):
        return None
    checks = record["json"].get("checks")
    if not isinstance(checks, list):
        return None
    node_ok, roots = False, []
    for check in checks:
        if not isinstance(check, dict):
            return None
        name = " ".join(str(check.get(key, "")) for key in ("name", "id", "label")).lower()
        status = str(check.get("status", "")).lower()
        detail = str(check.get("detail", "")).lower()
        if "node" in name:
            if status != "ok":
                return None
            node_ok = True
        if (
            "draft" in name
            and "jianying" not in name
            and "jianying" not in detail
            and ("capcut" in name or "capcut" in detail)
        ):
            if status != "ok":
                return None
            if "not found" in detail:
                return None
            found = re.findall(r"\bfound\s+\(([^()]+)\)\s*$", str(check.get("detail", "")), re.IGNORECASE)
            if len(found) != 1:
                return None
            candidate = Path(found[0])
            if not candidate.is_absolute():
                return None
            try:
                candidate = candidate.resolve(strict=True)
            except OSError:
                return None
            if not candidate.is_dir():
                return None
            roots.append(candidate)
    return roots[0] if node_ok and len(roots) == 1 else None


def _diagnose_ok(record: dict) -> bool:
    if not _stage_ok(record):
        return False
    evidence = record["json"]
    return (
        evidence.get("write_guard") == "ok"
        and evidence.get("supported", True) is not False
        and evidence.get("unsupported") is not True
        and evidence.get("unsafe") is not True
    )


def _register_ok(record: dict, drafts_root: Path) -> bool:
    if not _stage_ok(record):
        return False
    store_root = record["json"].get("store_root")
    if not isinstance(store_root, str) or not Path(store_root).is_absolute():
        return False
    try:
        return Path(store_root).resolve(strict=True) == drafts_root
    except OSError:
        return False


def _cleanup_staging(staging_dir: Path, staging_root: Path) -> dict:
    try:
        resolved_root = _trusted_directory(staging_root.parent, staging_root.name, create=False)
        resolved_staging = _trusted_directory(resolved_root, staging_dir.name, create=False)
    except ValueError:
        return {"attempted": False, "removed": False}
    try:
        shutil.rmtree(resolved_staging)
    except OSError as error:
        return {"attempted": True, "removed": False, "error": str(error)}
    return {"attempted": True, "removed": True}


def _safe_component(value: str) -> bool:
    return (
        isinstance(value, str)
        and value.isascii()
        and bool(value)
        and value[0].isalnum()
        and all(character.isalnum() or character in "_.-" for character in value)
        and not all(character == "." for character in value)
    )


def _validated_run_dir(run_dir: Path) -> Path:
    if run_dir.parent.name != "render" or not _safe_component(run_dir.name):
        raise ValueError("invalid run directory")
    try:
        render_root = run_dir.parent.resolve(strict=True)
        candidate = run_dir.resolve(strict=True)
    except OSError as error:
        raise ValueError("invalid run directory") from error
    if candidate.parent != render_root:
        raise ValueError("invalid run directory")
    return candidate


def _trusted_directory(parent: Path, name: str, create: bool) -> Path:
    """Return a normal direct child directory without traversing a symlink."""
    child = parent / name
    try:
        if parent.is_symlink() or not parent.is_dir() or child.parent != parent or child.is_symlink():
            raise ValueError("unsafe directory")
        if not child.exists():
            if not create:
                raise ValueError("unsafe directory")
            child.mkdir()
        if child.is_symlink() or not child.is_dir():
            raise ValueError("unsafe directory")
        resolved_parent = parent.resolve(strict=True)
        resolved_child = child.resolve(strict=True)
        if resolved_child.parent != resolved_parent:
            raise ValueError("unsafe directory")
        return resolved_child
    except OSError as error:
        raise ValueError("unsafe directory") from error


def _template_directory(template_dir: Optional[Path]) -> Optional[Path]:
    if template_dir is None:
        return None
    template = Path(template_dir)
    try:
        if template.is_symlink() or not template.is_dir():
            raise ValueError("invalid CapCut template draft")
        return template.resolve(strict=True)
    except OSError as error:
        raise ValueError("invalid CapCut template draft") from error


def _modern_diagnose_matches(staging: dict, target: dict) -> bool:
    staged, detected = staging.get("json"), target.get("json")
    candidates = detected.get("candidates") if isinstance(detected, dict) else None
    hashes = {
        candidate.get("timeline_hash")
        for candidate in candidates or []
        if isinstance(candidate, dict)
        and candidate.get("exists") is True
        and candidate.get("parseable_timeline") is True
        and isinstance(candidate.get("timeline_hash"), str)
        and candidate["timeline_hash"]
    }
    return (
        _diagnose_ok(target)
        and isinstance(staged, dict)
        and isinstance(detected, dict)
        and detected.get("modern_storage") is True
        and detected.get("diverged") is False
        and len(hashes) == 1
        and isinstance(staged.get("version"), str)
        and bool(staged["version"])
        and detected.get("version") == staged["version"]
    )


def _projects_match(record: dict, draft_dir: Path, draft_name: str) -> bool:
    if not _stage_ok(record):
        return False
    projects = record["json"].get("projects")
    if not isinstance(projects, list):
        return False
    for project in projects:
        if not isinstance(project, dict) or project.get("folder") != draft_name:
            continue
        path = project.get("path")
        if not isinstance(path, str) or not Path(path).is_absolute():
            continue
        try:
            candidate = Path(path).resolve(strict=True)
            if candidate.name in {"draft_info.json", "template-2.tmp"} and candidate.parent == draft_dir:
                return True
        except OSError:
            continue
    return False


def _batch_versions(run_dir: Path) -> tuple[list[str], int]:
    try:
        manifest = json.loads((run_dir / "batch_manifest.json").read_text(encoding="utf-8"))
        versions = manifest["versions"]
        requested_count = manifest["requested_count"]
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as error:
        raise ValueError("invalid batch manifest") from error
    ids = [item.get("video_id") for item in versions if isinstance(item, dict)]
    if (
        not isinstance(requested_count, int)
        or isinstance(requested_count, bool)
        or requested_count < 1
        or requested_count != len(versions)
        or len(ids) != len(versions)
        or any(
        not _safe_component(video_id)
        for video_id in ids
        )
    ):
        raise ValueError("invalid batch manifest")
    return ids, requested_count


def _versions(run_dir: Path) -> list[str]:
    return _batch_versions(run_dir)[0]


def _accepted(version_dir: Path) -> bool:
    try:
        roughcut = version_dir / "roughcut.mp4"
        report = json.loads((version_dir / "qc.json").read_text(encoding="utf-8"))
        return roughcut.is_file() and report.get("status") == "accepted" and report.get("sha256") == _sha256(roughcut)
    except (OSError, json.JSONDecodeError, AttributeError):
        return False


def _precut_media(source: Path, start_us: int, end_us: int, target: Path) -> None:
    duration_us = end_us - start_us
    if duration_us <= 0:
        raise ValueError("media range must have positive duration")
    try:
        media_args = (
            ["-map", "0:v:0", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-preset", "fast", "-movflags", "+faststart"]
            if target.suffix == ".mp4"
            else ["-map", "0:a:0", "-vn", "-c:a", "aac", "-b:a", "192k"]
        )
        result = subprocess.run(
            [
                "ffmpeg", "-v", "error", "-y",
                "-i", str(source),
                "-ss", f"{start_us / 1_000_000:.6f}",
                "-t", f"{duration_us / 1_000_000:.6f}",
                "-map_metadata", "-1", "-avoid_negative_ts", "make_zero",
                *media_args, str(target),
            ],
            capture_output=True,
            text=True,
            timeout=COMPILE_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        target.unlink(missing_ok=True)
        raise RuntimeError(str(error)) from error
    if result.returncode:
        target.unlink(missing_ok=True)
        raise RuntimeError(result.stderr.strip() or "ffmpeg pre-cut failed")


def _srt_timestamp(value_us: int) -> str:
    if isinstance(value_us, bool) or not isinstance(value_us, int) or value_us < 0:
        raise ValueError("invalid subtitle time")
    milliseconds = value_us // 1000
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    seconds, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{milliseconds:03}"


def _jianying_srt(timeline: dict, media_root: Path) -> str:
    entries = []
    for track in timeline.get("tracks", []):
        if track.get("type") not in {"text", "caption"}:
            continue
        for segment in track.get("segments", []):
            text = segment.get("text")
            if isinstance(text, str) and text.strip():
                time_range = segment["timeline_range"]
                entries.append((time_range["start_us"], time_range["end_us"], text.strip()))
    if entries:
        return "".join(
            f"{index}\n{_srt_timestamp(start)} --> {_srt_timestamp(end)}\n{text}\n\n"
            for index, (start, end, text) in enumerate(sorted(entries), 1)
        )
    captions = media_root / "audio" / "captions.srt"
    return captions.read_text(encoding="utf-8") if captions.is_file() else ""


def _verified_package(package_dir: Path) -> bool:
    try:
        checksums = json.loads((package_dir / "checksums.json").read_text(encoding="utf-8"))
        root = package_dir.resolve(strict=True)
        immutable = {
            path.relative_to(package_dir).as_posix(): path
            for path in package_dir.rglob("*")
            if path.is_file()
            and path.relative_to(package_dir).as_posix()
            not in {"checksums.json", "queue_report.json"}
            and path.relative_to(package_dir).parts[0] not in {"queue", "evidence"}
        }
        return (
            isinstance(checksums, dict)
            and bool(checksums)
            and (package_dir / "checksums.json").is_file()
            and not (package_dir / "checksums.json").is_symlink()
            and set(checksums) == set(immutable)
            and not any(
                path.is_symlink()
                for path in package_dir.rglob("*")
                if path.relative_to(package_dir).as_posix() != "queue_report.json"
                and path.relative_to(package_dir).parts[0] not in {"queue", "evidence"}
            )
            and all(
                isinstance(relative, str)
                and not Path(relative).is_absolute()
                and ".." not in Path(relative).parts
                and immutable[relative].resolve(strict=True).parent.is_relative_to(root)
                and immutable[relative].resolve(strict=True) == immutable[relative].absolute()
                and digest == _sha256(immutable[relative])
                for relative, digest in checksums.items()
            )
        )
    except (OSError, json.JSONDecodeError, AttributeError):
        return False


def build_jianying_package(run_dir: Path) -> Path:
    """Build an immutable, portable package for sequential JianYing import."""
    run_dir = _validated_run_dir(Path(run_dir))
    package_dir = run_dir / "jianying_package"
    if package_dir.exists() or package_dir.is_symlink():
        if package_dir.is_dir() and not package_dir.is_symlink() and _verified_package(package_dir):
            return package_dir.resolve()
        raise ValueError("invalid existing JianYing package")

    staging = run_dir / "jianying_package.tmp"
    if staging.exists() or staging.is_symlink():
        raise ValueError("unsafe JianYing package staging")
    staging.mkdir()
    media_dir = staging / "media"
    versions_output = staging / "versions"
    media_dir.mkdir()
    versions_output.mkdir()
    media_root = run_dir.parent.parent
    cut_cache = {}
    successful_media = set()
    report = {"status": "needs_attention", "versions": []}
    try:
        version_ids, requested_count = _batch_versions(run_dir)
        report["requested_count"] = requested_count
        versions_root = _trusted_directory(run_dir, "versions", create=False)
        for video_id in version_ids:
            entry = {"video_id": video_id, "status": "skipped"}
            version_staging = None
            version_media = set()
            version_path = versions_root / video_id
            if not version_path.exists() and not version_path.is_symlink():
                report["versions"].append(entry)
                continue
            try:
                version_dir = _trusted_directory(versions_root, video_id, create=False)
                if not _accepted(version_dir):
                    report["versions"].append(entry)
                    continue
                timeline = json.loads(roughcut_timeline_path(version_dir).read_text(encoding="utf-8"))
                tracks = []
                for track in timeline.get("tracks", []):
                    kind = track.get("type")
                    if kind in {"text", "caption"}:
                        continue
                    if kind not in {"video", "overlay", "voice", "music"}:
                        raise ValueError("unsupported JianYing track")
                    packaged_segments = []
                    for segment in track.get("segments", []):
                        source_range = segment["source_range"]
                        timeline_range = segment["timeline_range"]
                        start_us, end_us = source_range["start_us"], source_range["end_us"]
                        if (
                            isinstance(start_us, bool)
                            or isinstance(end_us, bool)
                            or not isinstance(start_us, int)
                            or not isinstance(end_us, int)
                            or end_us <= start_us
                            or timeline_range["end_us"] <= timeline_range["start_us"]
                        ):
                            raise ValueError("invalid segment range")
                        relative_source = _media_path(
                            segment.get("provenance", {}).get("source_id"),
                            media_root,
                            kind=kind,
                            source_fingerprint=segment.get("provenance", {}).get(
                                "source_fingerprint"
                            ),
                        )
                        source = media_root / relative_source
                        suffix = ".mp4" if kind in {"video", "overlay"} else ".m4a"
                        key = (_sha256(source), start_us, end_us, suffix)
                        packaged_path = cut_cache.get(key)
                        if packaged_path is None:
                            pending = media_dir / f"pending_{hashlib.sha256(repr(key).encode()).hexdigest()}{suffix}"
                            _precut_media(source, start_us, end_us, pending)
                            digest = _sha256(pending)
                            target = media_dir / f"{digest}{suffix}"
                            if target.exists():
                                pending.unlink()
                            else:
                                pending.replace(target)
                            packaged_path = f"media/{target.name}"
                            cut_cache[key] = packaged_path
                        version_media.add(packaged_path)
                        packaged_segments.append({
                            "segment_id": segment.get("segment_id"),
                            "path": packaged_path,
                            "timeline_start_us": timeline_range["start_us"],
                            "duration_us": timeline_range["end_us"] - timeline_range["start_us"],
                            "volume": segment.get("volume", 1),
                            "transform": segment.get("transform", {}),
                        })
                    tracks.append({
                        "track_id": track.get("track_id"),
                        "type": kind,
                        "segments": packaged_segments,
                    })
                version_staging = versions_output / f"{video_id}.tmp"
                version_staging.mkdir()
                subtitles = version_staging / "subtitles.srt"
                subtitles.write_text(_jianying_srt(timeline, media_root), encoding="utf-8")
                manifest = {
                    "video_id": video_id,
                    "draft_name": f"jianying_{video_id}",
                    "canvas": timeline.get("canvas", {}),
                    "tracks": tracks,
                    "subtitles": f"versions/{video_id}/subtitles.srt",
                }
                _write_json(version_staging / "manifest.json", manifest)
                version_staging.replace(versions_output / video_id)
                successful_media.update(version_media)
                entry["status"] = "handoff_ready"
            except (
                AttributeError, KeyError, OSError, RuntimeError, TypeError,
                ValueError, json.JSONDecodeError, subprocess.SubprocessError,
            ):
                if version_staging is not None and version_staging.is_dir() and not version_staging.is_symlink():
                    shutil.rmtree(version_staging)
                entry.update(status="failed", error="invalid_version")
            report["versions"].append(entry)
        for path in media_dir.iterdir():
            if path.is_file() and f"media/{path.name}" not in successful_media:
                path.unlink()
        ready = [entry for entry in report["versions"] if entry["status"] == "handoff_ready"]
        report["status"] = (
            "handoff_ready"
            if ready and not any(entry["status"] == "failed" for entry in report["versions"])
            else "needs_attention"
        )
        _write_json(staging / "package.json", report)
        checksums = {
            path.relative_to(staging).as_posix(): _sha256(path)
            for path in sorted(staging.rglob("*"))
            if path.is_file()
        }
        _write_json(staging / "checksums.json", checksums)
        if not _verified_package(staging):
            raise RuntimeError("JianYing package verification failed")
        staging.replace(package_dir)
        return package_dir.resolve()
    except Exception:
        if staging.is_dir() and not staging.is_symlink():
            shutil.rmtree(staging)
        raise


def _rebase_paths(spec: dict, media_root: Path, spec_dir: Path) -> dict:
    rebased = json.loads(json.dumps(spec))
    for track in rebased["tracks"]:
        for item in track["items"]:
            if "path" in item:
                item["path"] = os.path.relpath(media_root / item["path"], spec_dir).replace(os.sep, "/")
    for operation in rebased["operations"]:
        operation["path"] = os.path.relpath(media_root / operation["path"], spec_dir).replace(os.sep, "/")
    return rebased


def handoff_capcut(run_dir: Path, capcut_command: tuple[str, ...], template_dir: Optional[Path] = None) -> dict:
    run_dir = _validated_run_dir(Path(run_dir))
    command = tuple(capcut_command)
    if not command or any(not isinstance(part, str) or not part or "force-write" in part for part in command):
        raise ValueError("unsafe CapCut command")
    template_dir = _template_directory(template_dir)
    doctor = _run(command, ["doctor"], "doctor", CHECK_TIMEOUT)
    report = {"status": "needs_attention", "doctor": doctor, "versions": []}
    drafts_root = _capcut_drafts_root(doctor)
    if drafts_root is None:
        report["status"] = "blocked"
        return report
    media_root = run_dir.parent.parent
    version_ids = _versions(run_dir)
    try:
        versions_root = _trusted_directory(run_dir, "versions", create=False)
    except ValueError as error:
        report["versions"] = [
            {"video_id": video_id, "status": "failed", "stages": [], "failed_stage": "spec", "error": str(error)}
            for video_id in version_ids
        ]
        return report
    for video_id in version_ids:
        entry = {"video_id": video_id, "status": "skipped", "stages": []}
        version_path = versions_root / video_id
        if not version_path.exists() and not version_path.is_symlink():
            report["versions"].append(entry)
            continue
        try:
            version_dir = _trusted_directory(versions_root, video_id, create=False)
        except ValueError as error:
            entry.update(status="failed", failed_stage="spec", error=str(error))
            report["versions"].append(entry)
            continue
        if not _accepted(version_dir):
            report["versions"].append(entry)
            continue
        editor_dir = None
        try:
            editor_root = _trusted_directory(version_dir, "editor", create=True)
            editor_dir = _trusted_directory(editor_root, "capcut", create=True)
            staging_root = _trusted_directory(editor_dir, "staging", create=True)
            spec = _rebase_paths(capcut_compile_spec(json.loads(roughcut_timeline_path(version_dir).read_text(encoding="utf-8")), media_root), media_root, editor_dir)
            spec_path = editor_dir / f"{video_id}.json"
            draft_name = spec["name"]
            if not _safe_component(draft_name):
                raise ValueError("unsafe draft name")
            staging_dir = staging_root / draft_name
            draft_dir = drafts_root / draft_name
            _write_json(spec_path, spec)
            if staging_dir.exists() or staging_dir.is_symlink():
                entry.update(status="failed", failed_stage="staging_target")
                _write_json(editor_dir / "handoff.json", entry)
                report["versions"].append(entry)
                continue
            template_args = [] if template_dir is None else ["--template", str(template_dir)]
            stages = (
                ("compile_check", ["compile", str(spec_path), "--check", *template_args], CHECK_TIMEOUT),
                ("compile", ["compile", str(spec_path), *template_args, "--out", str(staging_dir)], COMPILE_TIMEOUT),
                ("diagnose_staging", ["diagnose", str(staging_dir)], CHECK_TIMEOUT),
                ("lint_staging", ["lint", str(staging_dir)], CHECK_TIMEOUT),
            )
            for stage, args, timeout in stages:
                result = _run(command, args, stage, timeout)
                entry["stages"].append(result)
                if not _stage_ok(result) or (stage == "diagnose_staging" and not _diagnose_ok(result)):
                    entry.update(status="failed", failed_stage=stage)
                    if stage in {"compile", "diagnose_staging", "lint_staging"}:
                        entry["cleanup"] = _cleanup_staging(staging_dir, staging_root)
                    break
                if stage == "compile":
                    try:
                        staging_dir = _trusted_directory(staging_root, draft_name, create=False)
                    except ValueError as error:
                        entry.update(status="failed", failed_stage="staging_target", error=str(error))
                        break
            else:
                staging_diagnose = next(item for item in entry["stages"] if item["stage"] == "diagnose_staging")
                if staging_diagnose["json"].get("modern_storage") is True:
                    if template_dir is None:
                        entry.update(status="failed", failed_stage="template_required")
                        entry["cleanup"] = _cleanup_staging(staging_dir, staging_root)
                    elif draft_dir.exists() or draft_dir.is_symlink():
                        entry.update(status="failed", failed_stage="promote_target")
                        entry["cleanup"] = _cleanup_staging(staging_dir, staging_root)
                    else:
                        result = _run(
                            command,
                            ["compile", str(spec_path), "--template", str(template_dir), "--out", str(draft_dir)],
                            "compile_target",
                            COMPILE_TIMEOUT,
                        )
                        entry["stages"].append(result)
                        if not _stage_ok(result):
                            entry.update(status="failed", failed_stage="compile_target")
                        else:
                            try:
                                draft_dir = _trusted_directory(drafts_root, draft_name, create=False)
                            except ValueError as error:
                                entry.update(status="failed", failed_stage="promote_target", error=str(error))
                            else:
                                diagnose = _run(command, ["diagnose", str(draft_dir)], "diagnose", CHECK_TIMEOUT)
                                entry["stages"].append(diagnose)
                                if not _modern_diagnose_matches(staging_diagnose, diagnose):
                                    entry.update(status="failed", failed_stage="target_validation")
                                else:
                                    try:
                                        draft_dir = _trusted_directory(drafts_root, draft_name, create=False)
                                    except ValueError as error:
                                        entry.update(status="failed", failed_stage="promote_target", error=str(error))
                                    else:
                                        lint = _run(command, ["lint", str(draft_dir)], "lint", CHECK_TIMEOUT)
                                        entry["stages"].append(lint)
                                        if not _stage_ok(lint):
                                            entry.update(status="failed", failed_stage="lint")
                                        else:
                                            try:
                                                draft_dir = _trusted_directory(drafts_root, draft_name, create=False)
                                            except ValueError as error:
                                                entry.update(status="failed", failed_stage="promote_target", error=str(error))
                                            else:
                                                projects = _run(
                                                    command,
                                                    ["projects", "--drafts", str(drafts_root), "--names"],
                                                    "projects",
                                                    CHECK_TIMEOUT,
                                                )
                                                entry["stages"].append(projects)
                                                if _projects_match(projects, draft_dir, draft_name):
                                                    entry["status"] = "handoff_ready"
                                                else:
                                                    entry.update(status="failed", failed_stage="target_validation")
                elif draft_dir.exists() or draft_dir.is_symlink():
                    entry.update(status="failed", failed_stage="promote_target")
                    entry["cleanup"] = _cleanup_staging(staging_dir, staging_root)
                else:
                    entry["promote"] = {"source": str(staging_dir), "target": str(draft_dir), "copied": False}
                    try:
                        shutil.copytree(staging_dir, draft_dir)
                    except OSError as error:
                        entry.update(status="failed", failed_stage="promote")
                        entry["promote"]["error"] = str(error)
                        entry["cleanup"] = _cleanup_staging(staging_dir, staging_root)
                    else:
                        entry["promote"]["copied"] = True
                        try:
                            draft_dir = _trusted_directory(drafts_root, draft_name, create=False)
                        except ValueError as error:
                            entry.update(status="failed", failed_stage="promote_target", error=str(error))
                        else:
                            stages = (
                                ("diagnose", ["diagnose", str(draft_dir)], CHECK_TIMEOUT),
                                ("lint", ["lint", str(draft_dir)], CHECK_TIMEOUT),
                                ("register", ["register", str(draft_dir), "--apply"], CHECK_TIMEOUT),
                            )
                            for stage, args, timeout in stages:
                                try:
                                    draft_dir = _trusted_directory(drafts_root, draft_name, create=False)
                                except ValueError as error:
                                    entry.update(status="failed", failed_stage="promote_target", error=str(error))
                                    break
                                args = [*args[:1], str(draft_dir), *args[2:]]
                                result = _run(command, args, stage, timeout)
                                entry["stages"].append(result)
                                if (
                                    not _stage_ok(result)
                                    or (stage == "diagnose" and not _diagnose_ok(result))
                                    or (stage == "register" and not _register_ok(result, drafts_root))
                                ):
                                    entry.update(status="failed", failed_stage=stage)
                                    break
                            else:
                                entry["status"] = "handoff_ready"
        except (AttributeError, KeyError, OSError, TypeError, ValueError, json.JSONDecodeError) as error:
            entry.update(status="failed", failed_stage="spec", error=str(error))
        if editor_dir is not None:
            _write_json(editor_dir / "handoff.json", entry)
        report["versions"].append(entry)
    if report["versions"] and all(item["status"] == "handoff_ready" for item in report["versions"]):
        report["status"] = "completed"
    return report
