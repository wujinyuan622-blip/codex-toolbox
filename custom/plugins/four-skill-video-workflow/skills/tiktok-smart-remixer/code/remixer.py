import copy
import hashlib
import json
import os
import shutil
import stat
import tempfile
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from itertools import product
from math import isclose, isfinite, prod
from pathlib import Path
from typing import Optional

from tiktok_remix.audio import validate_music_variants
from tiktok_remix.editor_handoff import (
    capcut_native_evidence_matches,
    jianying_native_evidence_matches,
    packaging_profile_bindings,
    run_capcut_packaging,
    run_jianying_packaging,
    validate_packaging_profiles,
)
from tiktok_remix.hyperframes_adapter import (
    build_hyperframes_project,
    hyperframes_evidence_is_fresh,
    verify_hyperframes_project,
)
from tiktok_remix.framework import (
    job_file, load_job, regular_file, schema_matches, sha256_path, utc_now,
    verified_manifest_file,
)
from tiktok_remix.io import atomic_write_json
from tiktok_remix.packaging import roughcut_timeline_path, sha256_file, write_packaged_timeline
from tiktok_remix.packaging_contract import (
    load_capability_registry,
    resolve_compatibility,
    write_compatibility,
)
from tiktok_remix.render import inspect_output, render_timeline
from tiktok_remix.scripts import _read_v2_artifact, _read_v2_object


FORMAL_INPUTS = (
    "audio/captions.srt",
    "audio/music_plan.json",
    "audio/timings.json",
    "audio/voice.wav",
    "materials/materials.json",
    "scripts/script.json",
    "templates/remix.json",
)
OPTIONAL_FORMAL_INPUTS = ("scripts/storyboard_plan.json",)


def load_audio_variants(job_dir: Path, *, mode: str = "single_voice") -> list[dict]:
    """Expose approved Legacy voice assets only when explicitly requested."""
    if mode != "voice_variant":
        return []
    try:
        from tiktok_remix.multi_voice import load_validated_audio_handoff
        return load_validated_audio_handoff(Path(job_dir))["assets"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError(f"multi-voice handoff: {error}") from error


def load_version_state(version_dir: Path) -> dict:
    status_path = version_dir / "status.json"
    if not status_path.is_file():
        return {}
    try:
        state = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"status": "inconsistent"}
    return state if isinstance(state, dict) else {"status": "inconsistent"}


def write_version_state(version_dir: Path, state: dict) -> None:
    version_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(version_dir / "status.json", state)


def _accepted_qc(version_dir: Path) -> bool:
    try:
        report = json.loads((version_dir / "qc.json").read_text(encoding="utf-8"))
        roughcut = version_dir / "roughcut.mp4"
        return (
            isinstance(report, dict)
            and report.get("status") == "accepted"
            and isinstance(report.get("sha256"), str)
            and roughcut.is_file()
            and report["sha256"] == _sha256(roughcut)
        )
    except (OSError, json.JSONDecodeError):
        return False


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: Path, payload: dict) -> None:
    atomic_write_json(path, payload)


def _manifest_version_ids(run_dir: Path) -> Optional[list[str]]:
    try:
        manifest = json.loads((run_dir / "batch_manifest.json").read_text(encoding="utf-8"))
        count = manifest.get("requested_count")
        versions = manifest.get("versions")
    except (OSError, json.JSONDecodeError, AttributeError):
        return None
    if (
        isinstance(count, bool)
        or not isinstance(count, int)
        or count < 1
        or not isinstance(versions, list)
        or len(versions) != count
    ):
        return None
    ids = [item.get("video_id") if isinstance(item, dict) else None for item in versions]
    if (
        any(
            not isinstance(video_id, str)
            or not video_id
            or not video_id[0].isalnum()
            or not video_id.isascii()
            or any(not (character.isalnum() or character in "_.-") for character in video_id)
            or all(character == "." for character in video_id)
            for video_id in ids
        )
        or len(set(ids)) != len(ids)
    ):
        return None
    return ids


def _version_dir(run_dir: Path, version_id: str) -> Optional[Path]:
    root = run_dir / "versions"
    path = root / version_id
    try:
        root_mode = root.lstat().st_mode
        trusted_run = run_dir.resolve(strict=True)
        if (
            stat.S_ISLNK(root_mode)
            or not stat.S_ISDIR(root_mode)
            or root.resolve(strict=True).parent != trusted_run
            or path.is_symlink()
            or not path.is_dir()
        ):
            return None
        resolved = path.resolve(strict=True)
        resolved.relative_to(root.resolve(strict=True))
        return resolved
    except (OSError, ValueError):
        return None


def _inconsistent_report() -> dict:
    return {
        "status": "needs_attention",
        "completed": [],
        "failed": [],
        "pending": [],
        "inconsistent": ["manifest"],
    }


def _roughcut_resume_stage(version_dir: Path, input_fingerprint: str) -> str:
    state = load_version_state(version_dir)
    if state.get("input_fingerprint") != input_fingerprint:
        return "plan"
    status = state.get("status")
    if status in {
        "packaging_planning", "compatibility_checking", "compatibility_passed",
        "compatibility_blocked",
        "hyperframes_previewing", "hyperframes_preview_passed", "capcut_draft_building",
        "capcut_native_verified", "jianying_draft_building", "jianying_native_verified",
        "packaging_qc_passed",
    }:
        return "skip" if _accepted_qc(version_dir) else "qc"
    if status == "failed" and state.get("failed_stage") in {
        "render", "packaging_plan", "compatibility", "hyperframes", "capcut", "jianying", "packaging_qc",
    }:
        return "skip" if _accepted_qc(version_dir) else "qc"
    roughcut_path = version_dir / "roughcut.mp4"
    if status in {"rendered", "qc_running", "qc_passed", "roughcut_qc_passed", "completed"} and not roughcut_path.is_file():
        return "render"
    if status == "rendered":
        return "qc"
    if status in {"qc_running", "qc_failed"}:
        return "qc"
    if status in {"qc_passed", "roughcut_qc_passed", "completed"}:
        return "skip" if _accepted_qc(version_dir) else "qc"
    if status in {"planned", "rendering", "failed"}:
        return "render"
    return "plan"


def _packaging_evidence(path: Path, expected_status: str) -> bool:
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("status") == expected_status
    except (OSError, json.JSONDecodeError, AttributeError):
        return False


def _canonical_sha256(value: dict) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")).hexdigest()


def _bound_compatibility(
    packaged_path: Path, registry: dict, profile_bindings: Optional[dict] = None,
) -> dict:
    packaged = json.loads(packaged_path.read_text(encoding="utf-8"))
    report = resolve_compatibility(packaged["required_capabilities"], registry)
    report["binding"] = {
        "packaged_timeline_sha256": sha256_file(packaged_path),
        "required_capabilities": sorted(set(packaged["required_capabilities"])),
        "registry_sha256": _canonical_sha256(registry),
        "targets": copy.deepcopy(registry["targets"]),
    }
    if profile_bindings is not None:
        report["binding"]["profiles"] = copy.deepcopy(profile_bindings)
    return report


def _compatibility_matches(
    version_dir: Path,
    state: dict,
    registry: Optional[dict],
    capcut_template: Optional[Path],
    jianying_profile: Optional[Path],
) -> bool:
    if registry is None or not _sha256_value(state.get("compatibility_sha256")):
        return False
    path = version_dir / "compatibility.json"
    try:
        expected = _bound_compatibility(
            version_dir / "timeline.packaged.json", registry,
        )
        if expected["status"] == "passed":
            expected = _bound_compatibility(
                version_dir / "timeline.packaged.json",
                registry,
                packaging_profile_bindings(
                    registry, capcut_template, jianying_profile,
                ),
            )
        return (
            json.loads(path.read_text(encoding="utf-8"))
            == expected
            and sha256_file(path) == state["compatibility_sha256"]
        )
    except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
        return False


def _packaged_timeline_matches_roughcut(version_dir: Path, state: dict) -> bool:
    try:
        packaged_path = version_dir / "timeline.packaged.json"
        packaged = json.loads(packaged_path.read_text(encoding="utf-8"))
        timeline_hash = sha256_file(roughcut_timeline_path(version_dir))
        return (
            isinstance(packaged, dict)
            and packaged.get("parent_timeline_sha256") == timeline_hash
            and _sha256_value(state.get("packaged_timeline_sha256"))
            and state["packaged_timeline_sha256"] == sha256_file(packaged_path)
        )
    except (OSError, ValueError, json.JSONDecodeError):
        return False


def _failed_packaging_resume_stage(
    version_dir: Path,
    state: dict,
    registry: Optional[dict],
    job_dir: Optional[Path],
    capcut_template: Optional[Path],
    jianying_profile: Optional[Path],
) -> str:
    """Validate only the completed prefix, then resume the failed V2 stage."""
    failed_stage = state.get("failed_stage")
    if failed_stage not in {
        "render", "packaging_plan", "compatibility", "hyperframes", "capcut", "jianying", "packaging_qc",
    }:
        return "packaging_plan"
    if failed_stage == "render":
        return "compatibility"
    if failed_stage == "packaging_plan":
        return "packaging_plan"
    compatibility_fresh = (
        _compatibility_matches(
            version_dir, state, registry,
            capcut_template, jianying_profile,
        )
        if registry is not None
        else _packaging_evidence(
            version_dir / "compatibility.json", "passed",
        )
    )
    if not compatibility_fresh:
        return "compatibility"
    if failed_stage == "compatibility":
        return "compatibility"
    if not hyperframes_evidence_is_fresh(
        version_dir / "hyperframes", version_dir / "timeline.packaged.json",
    ):
        return "hyperframes"
    if failed_stage == "hyperframes":
        return "hyperframes"
    if not (
        registry is not None and job_dir is not None and capcut_native_evidence_matches(
            version_dir, job_dir, registry, capcut_template,
        )
    ):
        return "capcut"
    if failed_stage == "capcut":
        return "capcut"
    if not (
        registry is not None and job_dir is not None and jianying_native_evidence_matches(
            version_dir, job_dir, registry, jianying_profile,
        )
    ):
        return "jianying"
    return "jianying" if failed_stage == "jianying" else "packaging_qc"


def resume_stage(
    version_dir: Path,
    input_fingerprint: str,
    packaging_fingerprint: Optional[str] = None,
    *,
    registry: Optional[dict] = None,
    job_dir: Optional[Path] = None,
    capcut_template: Optional[Path] = None,
    jianying_profile: Optional[Path] = None,
) -> str:
    """Return the earliest V1 or V2 stage whose durable evidence is absent."""
    roughcut_stage = _roughcut_resume_stage(version_dir, input_fingerprint)
    if roughcut_stage != "skip":
        return roughcut_stage
    state = load_version_state(version_dir)
    if (
        packaging_fingerprint is not None
        and state.get("packaging_input_fingerprint") != packaging_fingerprint
    ):
        return "packaging_plan"
    if not _packaged_timeline_matches_roughcut(version_dir, state):
        return "packaging_plan"
    status = state.get("status")
    if status == "failed":
        return _failed_packaging_resume_stage(
            version_dir, state, registry, job_dir, capcut_template, jianying_profile,
        )
    if status in {"packaging_planning", "qc_passed", "completed", None}:
        return "packaging_plan"
    if registry is not None and not _compatibility_matches(
        version_dir, state, registry, capcut_template, jianying_profile,
    ):
        return "compatibility"
    if status in {"compatibility_checking", "compatibility_blocked"}:
        return "compatibility"
    if status == "compatibility_passed":
        return "hyperframes"
    if status == "hyperframes_previewing" or not hyperframes_evidence_is_fresh(
        version_dir / "hyperframes", version_dir / "timeline.packaged.json",
    ):
        return "hyperframes"
    if status == "hyperframes_preview_passed":
        return "capcut"
    if status == "capcut_draft_building" or not (
        registry is not None and job_dir is not None and capcut_native_evidence_matches(
            version_dir, job_dir, registry, capcut_template,
        )
    ):
        return "capcut"
    if status == "capcut_native_verified":
        return "jianying"
    if status == "jianying_draft_building" or not (
        registry is not None and job_dir is not None and jianying_native_evidence_matches(
            version_dir, job_dir, registry, jianying_profile,
        )
    ):
        return "jianying"
    if status == "jianying_native_verified" or not _packaging_evidence(
        version_dir / "packaging_qc.json", "accepted"
    ):
        return "packaging_qc"
    return "skip"


def render_versions(version_dirs: list[Path], input_fingerprint: str, renderer) -> dict:
    for version_dir in version_dirs:
        if _roughcut_resume_stage(version_dir, input_fingerprint) != "render":
            continue
        write_version_state(
            version_dir,
            {"status": "rendering", "input_fingerprint": input_fingerprint},
        )
        try:
            renderer(version_dir)
            if not (version_dir / "roughcut.mp4").is_file():
                raise RuntimeError("renderer did not create roughcut.mp4")
        except Exception as error:
            write_version_state(
                version_dir,
                {
                    "status": "failed",
                    "input_fingerprint": input_fingerprint,
                    "error": str(error),
                },
            )
        else:
            write_version_state(
                version_dir,
                {"status": "rendered", "input_fingerprint": input_fingerprint},
            )
    failed = sorted(
        version_dir.name
        for version_dir in version_dirs
        if load_version_state(version_dir).get("status") == "failed"
    )
    return {"status": "needs_attention" if failed else "pending", "failed": failed}


def _render_version(version_dir: Path, input_fingerprint: str) -> dict:
    """Render and QC one version; safe for a ProcessPool worker."""
    stage = _roughcut_resume_stage(version_dir, input_fingerprint)
    if stage == "skip":
        return {"version": version_dir.name, "status": "skipped"}
    try:
        timeline_path = roughcut_timeline_path(version_dir)
        if stage == "qc":
            write_version_state(
                version_dir,
                {"status": "qc_running", "input_fingerprint": input_fingerprint},
            )
            qc = inspect_output(
                json.loads(timeline_path.read_text(encoding="utf-8")),
                version_dir / "roughcut.mp4",
            )
            _write_json(version_dir / "qc.json", qc)
        else:
            write_version_state(
                version_dir,
                {"status": "rendering", "input_fingerprint": input_fingerprint},
            )
            render_timeline(timeline_path, version_dir / "roughcut.mp4")
        if not _accepted_qc(version_dir):
            raise RuntimeError("QC did not accept roughcut")
        write_version_state(
            version_dir,
            {"status": "roughcut_qc_passed", "input_fingerprint": input_fingerprint},
        )
        return {"version": version_dir.name, "status": "roughcut_qc_passed"}
    except Exception as error:
        write_version_state(
            version_dir,
            {
                "status": "failed",
                "input_fingerprint": input_fingerprint,
                "error": str(error),
            },
        )
        return {"version": version_dir.name, "status": "failed", "error": str(error)}


def batch_report(run_dir: Path, input_fingerprint: str) -> dict:
    version_ids = _manifest_version_ids(run_dir)
    if version_ids is None:
        return _inconsistent_report()
    version_dirs = [_version_dir(run_dir, video_id) for video_id in version_ids]
    failed = []
    completed = []
    pending = []
    for version_id, version_dir in zip(version_ids, version_dirs):
        if version_dir is None:
            pending.append(version_id)
            continue
        if _roughcut_resume_stage(version_dir, input_fingerprint) == "skip":
            completed.append(version_dir.name)
        elif load_version_state(version_dir).get("status") == "failed":
            failed.append(version_dir.name)
        else:
            pending.append(version_dir.name)
    return {
        "status": "completed" if not failed and not pending else "needs_attention",
        "completed": completed,
        "failed": failed,
        "pending": pending,
    }


def run_batch(run_dir: Path, input_fingerprint: str, workers: int, progress=None) -> dict:
    if isinstance(workers, bool) or not isinstance(workers, int) or not 1 <= workers <= 8:
        raise ValueError("workers must be in 1..8")
    version_ids = _manifest_version_ids(run_dir)
    if version_ids is None:
        report = _inconsistent_report()
        _write_json(run_dir / "batch_report.json", report)
        return report
    version_dirs = [_version_dir(run_dir, video_id) for video_id in version_ids]
    terminal = 0

    def update_progress() -> None:
        if progress and (terminal % 10 == 0 or terminal == len(version_dirs)):
            progress({"event": "progress", "terminal": terminal, "total": len(version_dirs)})

    to_render: list[Path] = []
    for version_dir in version_dirs:
        if version_dir is None:
            terminal += 1
            update_progress()
            continue
        if _roughcut_resume_stage(version_dir, input_fingerprint) == "skip":
            terminal += 1
            update_progress()
        else:
            to_render.append(version_dir)
    def finish(version_dir: Path, future=None) -> None:
        nonlocal terminal
        try:
            if future is None:
                _render_version(version_dir, input_fingerprint)
            else:
                future.result()
        except Exception as error:
            write_version_state(
                version_dir,
                {"status": "failed", "input_fingerprint": input_fingerprint, "error": str(error)},
            )
        terminal += 1
        update_progress()

    if to_render:
        try:
            executor = ProcessPoolExecutor(max_workers=workers)
        except PermissionError:
            # ponytail: sandboxed macOS can forbid pool construction via POSIX semaphores.
            for version_dir in to_render:
                finish(version_dir)
        else:
            with executor:
                futures = {}
                for version_dir in to_render:
                    try:
                        future = executor.submit(_render_version, version_dir, input_fingerprint)
                    except Exception as error:
                        write_version_state(
                            version_dir,
                            {"status": "failed", "input_fingerprint": input_fingerprint, "error": str(error)},
                        )
                        terminal += 1
                        update_progress()
                    else:
                        futures[future] = version_dir
                for future in as_completed(futures):
                    finish(futures[future], future)
    report = batch_report(run_dir, input_fingerprint)
    _write_json(run_dir / "batch_report.json", report)
    return report


def _packaging_fingerprint(
    job_dir: Path,
    registry_path: Path,
    capcut_template: Optional[Path],
    jianying_profile: Optional[Path],
) -> str:
    digest = hashlib.sha256()
    paths = [
        Path(registry_path),
        Path(job_dir) / "product.md",
        Path(job_dir) / "templates" / "packaging.json",
        Path(job_dir) / "templates" / "visual-style.json",
    ]
    if capcut_template is not None:
        paths.extend(sorted(Path(capcut_template).rglob("*")))
    if jianying_profile is not None:
        paths.append(Path(jianying_profile))
    for path in paths:
        if not path.is_file():
            continue
        digest.update(str(path).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _packaging_state(
    version_dir: Path,
    status: str,
    input_fingerprint: str,
    packaging_fingerprint: str,
    **extra,
) -> None:
    previous = load_version_state(version_dir)
    state = {
        "status": status,
        "input_fingerprint": input_fingerprint,
        "packaging_input_fingerprint": packaging_fingerprint,
        "target_profiles": {
            "capcut": "macos-capcut-9.1",
            "jianying": "windows-jianying-runtime-profile",
        },
        **extra,
    }
    for field in (
        "roughcut_timeline_sha256", "packaged_timeline_sha256",
        "compatibility_sha256", "capcut_evidence_sha256",
        "jianying_evidence_sha256",
    ):
        if field in previous and field not in state:
            state[field] = previous[field]
    write_version_state(version_dir, state)


def _sha256_value(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(item in "0123456789abcdef" for item in value)


def _packaging_report(
    run_dir: Path, input_fingerprint: str,
) -> dict:
    version_ids = _manifest_version_ids(run_dir)
    if version_ids is None:
        report = _inconsistent_report()
        report.update({
            "roughcut_passed": [], "packaging_blocked": [],
            "capcut_verified": [], "jianying_verified": [],
        })
        return report
    report = {
        "roughcut_passed": [], "packaging_blocked": [],
        "capcut_verified": [], "jianying_verified": [],
        "completed": [], "failed": [], "pending": [],
    }
    for version_id in version_ids:
        version_dir = _version_dir(run_dir, version_id)
        if version_dir is None:
            report["pending"].append(version_id)
            continue
        state = load_version_state(version_dir)
        if _accepted_qc(version_dir) and state.get("input_fingerprint") == input_fingerprint:
            report["roughcut_passed"].append(version_id)
        if _packaging_evidence(version_dir / "compatibility.json", "blocked"):
            report["packaging_blocked"].append(version_id)
        if state.get("status") == "failed":
            report["failed"].append(version_id)
        elif version_id not in report["packaging_blocked"]:
            report["pending"].append(version_id)
    report["status"] = (
        "completed"
        if len(report["completed"]) == len(version_ids)
        else "needs_attention"
    )
    return report


def _prepare_one_packaging(
    version_dir: Path,
    job_dir: Path,
    input_fingerprint: str,
    packaging_fingerprint: str,
    registry: dict,
    capcut_template: Optional[Path],
    jianying_profile: Optional[Path],
) -> bool:
    stage = resume_stage(
        version_dir, input_fingerprint, packaging_fingerprint, registry=registry,
        job_dir=job_dir, capcut_template=capcut_template, jianying_profile=jianying_profile,
    )
    if stage in {"plan", "render", "qc"}:
        raise RuntimeError("roughcut must pass QC before packaging")
    if stage == "skip":
        return True
    if stage == "packaging_plan":
        _packaging_state(version_dir, "packaging_planning", input_fingerprint, packaging_fingerprint)
        packaged_path = write_packaged_timeline(job_dir, version_dir)
        _packaging_state(
            version_dir, "packaging_planning", input_fingerprint, packaging_fingerprint,
            roughcut_timeline_sha256=sha256_file(roughcut_timeline_path(version_dir)),
            packaged_timeline_sha256=sha256_file(packaged_path),
        )
    packaged_path = version_dir / "timeline.packaged.json"
    compatibility = _bound_compatibility(packaged_path, registry)
    state = load_version_state(version_dir)
    compatibility_path = version_dir / "compatibility.json"
    try:
        current_compatibility = json.loads(
            compatibility_path.read_text(encoding="utf-8"),
        )
        base_current = copy.deepcopy(current_compatibility)
        base_current.get("binding", {}).pop("profiles", None)
        fresh = (
            base_current == compatibility
            and _sha256_value(state.get("compatibility_sha256"))
            and sha256_file(compatibility_path) == state["compatibility_sha256"]
        )
    except (OSError, json.JSONDecodeError, TypeError):
        fresh = False
    if fresh:
        return compatibility["status"] == "passed"
    _packaging_state(
        version_dir, "compatibility_checking",
        input_fingerprint, packaging_fingerprint,
    )
    compatibility_path = write_compatibility(version_dir, compatibility)
    status = (
        "compatibility_passed"
        if compatibility["status"] == "passed"
        else "compatibility_blocked"
    )
    _packaging_state(
        version_dir, status, input_fingerprint, packaging_fingerprint,
        compatibility_sha256=sha256_file(compatibility_path),
    )
    return compatibility["status"] == "passed"


def _run_one_packaging(
    version_dir: Path,
    job_dir: Path,
    input_fingerprint: str,
    packaging_fingerprint: str,
    registry: dict,
    capcut_template: Optional[Path],
    jianying_profile: Optional[Path],
) -> None:
    stage = resume_stage(
        version_dir, input_fingerprint, packaging_fingerprint,
        registry=registry, job_dir=job_dir,
        capcut_template=capcut_template, jianying_profile=jianying_profile,
    )
    if stage == "skip":
        return
    ranks = {
        "compatibility": 1, "hyperframes": 2, "capcut": 3, "jianying": 4, "packaging_qc": 5,
    }
    current = ranks.get(stage)
    if current is None:
        raise RuntimeError(f"unknown packaging stage: {stage}")
    packaged_path = version_dir / "timeline.packaged.json"
    if current <= ranks["hyperframes"]:
        _packaging_state(version_dir, "hyperframes_previewing", input_fingerprint, packaging_fingerprint)
        preview_dir = version_dir / "hyperframes"
        build_hyperframes_project(
            packaged_path, job_dir / "templates" / "visual-style.json", preview_dir,
        )
        verify_hyperframes_project(preview_dir)
        _packaging_state(version_dir, "hyperframes_preview_passed", input_fingerprint, packaging_fingerprint)
    if current <= ranks["capcut"]:
        _packaging_state(version_dir, "capcut_draft_building", input_fingerprint, packaging_fingerprint)
        result = run_capcut_packaging(version_dir, job_dir, registry, capcut_template)
        if result.get("status") != "verified":
            raise RuntimeError("CapCut native verification did not pass")
        _packaging_state(
            version_dir, "capcut_native_verified", input_fingerprint, packaging_fingerprint,
            capcut_evidence_sha256=sha256_file(version_dir / "capcut" / "native_evidence.json"),
        )
    if current <= ranks["jianying"]:
        _packaging_state(version_dir, "jianying_draft_building", input_fingerprint, packaging_fingerprint)
        result = run_jianying_packaging(version_dir, job_dir, registry, jianying_profile)
        if result.get("status") != "verified":
            raise RuntimeError("JianYing native verification did not pass")
        _packaging_state(
            version_dir, "jianying_native_verified", input_fingerprint, packaging_fingerprint,
            jianying_evidence_sha256=sha256_file(version_dir / "jianying" / "native_evidence.json"),
        )
    state = load_version_state(version_dir)
    qc = {
        "status": "accepted",
        "input_fingerprint": input_fingerprint,
        "packaging_input_fingerprint": packaging_fingerprint,
        "packaged_timeline_sha256": sha256_file(packaged_path),
        "capcut_evidence_sha256": state.get("capcut_evidence_sha256"),
        "jianying_evidence_sha256": state.get("jianying_evidence_sha256"),
    }
    if not all(_sha256_value(qc[name]) for name in (
        "packaged_timeline_sha256", "capcut_evidence_sha256", "jianying_evidence_sha256",
    )):
        raise RuntimeError("native evidence hashes are missing")
    _write_json(version_dir / "packaging_qc.json", qc)
    _packaging_state(version_dir, "packaging_qc_passed", input_fingerprint, packaging_fingerprint)


def run_packaging(
    run_dir: Path,
    registry_path: Path,
    workers: int,
    progress=None,
    capcut_template: Optional[Path] = None,
    jianying_profile: Optional[Path] = None,
) -> dict:
    """Advance accepted rough-cuts through the evidence-gated V2 workflow."""
    if isinstance(workers, bool) or not isinstance(workers, int) or not 1 <= workers <= 8:
        raise ValueError("workers must be in 1..8")
    run_dir, registry_path = Path(run_dir), Path(registry_path)
    version_ids = _manifest_version_ids(run_dir)
    if version_ids is None:
        report = _packaging_report(run_dir, "")
        _write_json(run_dir / "packaging_report.json", report)
        return report
    try:
        manifest = json.loads((run_dir / "batch_manifest.json").read_text(encoding="utf-8"))
        input_fingerprint = manifest["input_fingerprint"]
        if not isinstance(input_fingerprint, str) or not input_fingerprint:
            raise ValueError("invalid batch manifest")
        registry = load_capability_registry(registry_path)
        job_dir = run_dir.parent.parent
        if fingerprint_inputs(job_dir) != input_fingerprint:
            raise ValueError("input fingerprint changed; create a new plan")
        packaging_fingerprint = _packaging_fingerprint(
            job_dir, registry_path, capcut_template, jianying_profile,
        )
    except (OSError, json.JSONDecodeError, KeyError, ValueError) as error:
        raise ValueError(f"invalid packaging inputs: {error}") from error
    candidates = []
    for version_id in version_ids:
        version_dir = _version_dir(run_dir, version_id)
        if version_dir is None:
            continue
        try:
            if _prepare_one_packaging(
                version_dir, job_dir, input_fingerprint, packaging_fingerprint,
                registry, capcut_template, jianying_profile,
            ):
                candidates.append(version_id)
        except Exception as error:
            _packaging_state(
                version_dir, "failed", input_fingerprint,
                packaging_fingerprint, error=str(error),
                failed_stage="packaging_plan",
            )
    if candidates:
        try:
            validate_packaging_profiles(
                registry_path, capcut_template, jianying_profile,
            )
            profile_bindings = packaging_profile_bindings(
                registry, capcut_template, jianying_profile,
            )
        except (OSError, ValueError) as error:
            for version_id in candidates:
                version_dir = _version_dir(run_dir, version_id)
                compatibility = _bound_compatibility(
                    version_dir / "timeline.packaged.json", registry,
                )
                compatibility.update({
                    "status": "blocked",
                    "profile_error": str(error),
                })
                path = write_compatibility(version_dir, compatibility)
                _packaging_state(
                    version_dir, "compatibility_blocked",
                    input_fingerprint, packaging_fingerprint,
                    compatibility_sha256=sha256_file(path),
                )
            report = _packaging_report(run_dir, input_fingerprint)
            _write_json(run_dir / "packaging_report.json", report)
            return report
        for version_id in candidates:
            version_dir = _version_dir(run_dir, version_id)
            compatibility = _bound_compatibility(
                version_dir / "timeline.packaged.json",
                registry,
                profile_bindings,
            )
            path = write_compatibility(version_dir, compatibility)
            state = load_version_state(version_dir)
            _packaging_state(
                version_dir, state.get("status", "compatibility_passed"),
                input_fingerprint, packaging_fingerprint,
                compatibility_sha256=sha256_file(path),
            )

    def package_one(version_id: str) -> None:
        version_dir = _version_dir(run_dir, version_id)
        if version_dir is not None:
            try:
                _run_one_packaging(
                    version_dir, job_dir, input_fingerprint, packaging_fingerprint,
                    registry, capcut_template, jianying_profile,
                )
            except Exception as error:
                failed_stage = resume_stage(
                    version_dir, input_fingerprint, packaging_fingerprint, registry=registry,
                    job_dir=job_dir, capcut_template=capcut_template,
                    jianying_profile=jianying_profile,
                )
                _packaging_state(
                    version_dir, "failed", input_fingerprint, packaging_fingerprint,
                    error=str(error), failed_stage=failed_stage,
                )
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(package_one, version_id) for version_id in candidates]
        for index, future in enumerate(futures, 1):
            future.result()
            if progress:
                progress({"event": "progress", "terminal": index, "total": len(version_ids)})
    report = _packaging_report(run_dir, input_fingerprint)
    _write_json(run_dir / "packaging_report.json", report)
    return report


def _music_source(job_dir: Path, source_id) -> Path:
    if not isinstance(source_id, str) or not source_id:
        raise ValueError("selected music path is invalid")
    source = Path(source_id)
    absolute = source.is_absolute()
    if not absolute:
        source = job_dir / source
    try:
        source = source.resolve(strict=True)
    except FileNotFoundError as error:
        raise ValueError("selected music file does not exist") from error
    if not source.is_file():
        raise ValueError("selected music file does not exist")
    if not absolute:
        try:
            source.relative_to(job_dir.resolve())
        except ValueError as error:
            raise ValueError("selected music is outside job inputs") from error
    return source


def fingerprint_inputs(job_dir: Path) -> str:
    digest = hashlib.sha256()
    for relative_path in FORMAL_INPUTS:
        digest.update((job_dir / relative_path).read_bytes())
    for relative_path in OPTIONAL_FORMAL_INPUTS:
        path = job_dir / relative_path
        if path.is_file():
            digest.update(path.read_bytes())
    music_plan = json.loads((job_dir / "audio" / "music_plan.json").read_text(encoding="utf-8"))
    for variant in validate_music_variants(music_plan):
        with _music_source(job_dir, variant.get("file")).open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def sequence_similarity(left: tuple[str, ...], right: tuple[str, ...]) -> float:
    if not left and not right:
        return 0.0
    return sum(a == b for a, b in zip(left, right)) / max(len(left), len(right))


def _load_inputs(job_dir: Path) -> tuple[dict, dict, dict, dict, dict]:
    return tuple(
        json.loads((job_dir / relative_path).read_text(encoding="utf-8"))
        for relative_path in (
            "materials/materials.json",
            "scripts/script.json",
            "audio/timings.json",
            "templates/remix.json",
            "audio/music_plan.json",
        )
    )


def _selected_music(
    job_dir: Path,
    variants: list,
    version_number: int,
    duration_us: int,
) -> Optional[dict]:
    if not variants:
        return None
    music = dict(variants[(version_number - 1) % len(variants)])
    source_id = music.get("file")
    source = _music_source(job_dir, source_id)
    if Path(source_id).is_absolute():
        music["file"] = str(source)
    else:
        music["file"] = source.relative_to(job_dir.resolve()).as_posix()
    if _sha256(source) != music.get("sha256"):
        raise ValueError("selected music SHA-256 mismatch")
    source_start = music["source_start"]
    music_duration = music["duration"]
    source_start_us = round(source_start * 1_000_000)
    source_end_us = round((source_start + music_duration) * 1_000_000)
    if source_end_us - source_start_us < duration_us:
        raise ValueError("selected music is shorter than the timeline")
    return music


def _eligible_clips(job_dir: Path, clips: list, category: str, duration: float) -> list[dict]:
    return sorted(
        (
            clip
            for clip in clips
            if clip.get("category") == category
            and clip.get("licensed") is True
            and clip.get("status") == "ready"
            and clip.get("review_status") == "approved"
            and isinstance(clip.get("duration"), (int, float))
            and not isinstance(clip["duration"], bool)
            and clip["duration"] >= duration
            and isinstance(clip.get("quality_score"), (int, float))
            and not isinstance(clip["quality_score"], bool)
            and clip["quality_score"] >= 70
            and isinstance(clip.get("width"), int)
            and isinstance(clip.get("height"), int)
            and clip["height"] > clip["width"]
            and isinstance(clip.get("file"), str)
            and (job_dir / clip["file"]).is_file()
        ),
        key=lambda clip: clip["clip_id"],
    )


def _segment_plan(script: dict, timings: dict) -> list[tuple[str, int, int]]:
    timing_by_id = {
        item.get("segment_id"): item
        for item in timings.get("segments", [])
        if isinstance(item, dict)
    }
    narration = []
    for segment in script.get("segments", []):
        timing = timing_by_id.get(segment.get("segment_id"), {})
        start = timing.get("start")
        end = timing.get("end")
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or end <= start:
            raise ValueError("invalid timing segment")
        narration.append(
            (
                segment.get("material_category") or segment.get("role"),
                round(start * 1_000_000),
                round(end * 1_000_000),
            )
        )
    if not narration:
        raise ValueError("script has no segments")
    duration = timings.get("duration")
    if (
        isinstance(duration, bool)
        or not isinstance(duration, (int, float))
        or not isfinite(duration)
        or duration < narration[-1][2] / 1_000_000
    ):
        raise ValueError("invalid timing duration")
    duration_us = round(duration * 1_000_000)
    return [
        (
            category,
            0 if index == 0 else start,
            narration[index + 1][1] if index + 1 < len(narration) else duration_us,
        )
        for index, (category, start, _) in enumerate(narration)
    ]


def _storyboard_plan(storyboard: dict, timings: dict) -> tuple[list[tuple[str, int, int]], list[str]]:
    if not isinstance(storyboard, dict) or storyboard.get("status") != "approved_gate_c":
        raise ValueError("storyboard is not approved at Gate C")
    shots = storyboard.get("shots")
    if not isinstance(shots, list) or not shots:
        raise ValueError("approved storyboard has no shots")
    duration = timings.get("duration")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not isfinite(duration):
        raise ValueError("invalid timing duration")
    duration_us = round(duration * 1_000_000)
    segments = []
    preferred = []
    expected_start = 0
    for shot in shots:
        if not isinstance(shot, dict):
            raise ValueError("invalid storyboard shot")
        category = shot.get("category")
        clip_id = shot.get("clip_id")
        start = shot.get("timeline_in")
        end = shot.get("timeline_out")
        if (
            not isinstance(category, str) or not category
            or not isinstance(clip_id, str) or not clip_id
            or isinstance(start, bool) or not isinstance(start, (int, float)) or not isfinite(start)
            or isinstance(end, bool) or not isinstance(end, (int, float)) or not isfinite(end)
        ):
            raise ValueError("invalid storyboard shot")
        start_us = round(start * 1_000_000)
        end_us = round(end * 1_000_000)
        if start_us != expected_start or end_us <= start_us or end_us > duration_us:
            raise ValueError("storyboard shots must be continuous and within audio duration")
        segments.append((category, start_us, end_us))
        preferred.append(clip_id)
        expected_start = end_us
    if duration_us - expected_start > 100_000:
        raise ValueError("storyboard does not cover the approved audio duration")
    if len(preferred) != len(set(preferred)):
        raise ValueError("approved storyboard reuses a clip")
    return segments, preferred


def _selection_for(
    pools: list[list[dict]], usage: dict[str, int], candidate_number: int
) -> Optional[tuple[dict, ...]]:
    base = min(map(len, pools))
    first = candidate_number % base
    second = candidate_number // base % base
    third = candidate_number // (base * base)
    selected = []
    reserved = set()
    for index, pool in enumerate(pools):
        desired = (first + (index + 1) * second + (index + 1) ** 2 * third) % len(pool)
        available = [
            (position, clip)
            for position, clip in enumerate(pool)
            if clip["clip_id"] not in reserved
        ]
        if not available:
            return None
        selected.append(
            min(
                available,
                key=lambda item: (
                    usage[item[1]["clip_id"]],
                    (item[0] - desired) % len(pool),
                ),
            )[1]
        )
        reserved.add(selected[-1]["clip_id"])
    return tuple(selected)


def _accept_selection(
    selection: Optional[tuple[dict, ...]],
    sequences: list[tuple[str, ...]],
    signatures: set[tuple[str, ...]],
) -> Optional[tuple[tuple[str, ...], float]]:
    if selection is None:
        return None
    sequence = tuple(clip["clip_id"] for clip in selection)
    if len(sequence) != len(set(sequence)) or sequence in signatures:
        return None
    similarity = max(
        (sequence_similarity(sequence, prior) for prior in sequences),
        default=0.0,
    )
    if similarity > 0.80:
        return None
    return sequence, similarity


def _fallback_selection(
    pools: list[list[dict]],
    usage: dict[str, int],
    sequences: list[tuple[str, ...]],
    signatures: set[tuple[str, ...]],
) -> Optional[tuple[tuple[dict, ...], tuple[str, ...], float]]:
    candidates = []
    for indexes in product(*(range(len(pool)) for pool in pools)):
        selection = tuple(pool[index] for pool, index in zip(pools, indexes))
        accepted = _accept_selection(selection, sequences, signatures)
        if accepted is not None:
            sequence, similarity = accepted
            candidates.append(
                (
                    sum(indexes) % 2,
                    max(usage[clip["clip_id"]] + 1 for clip in selection),
                    sum((usage[clip["clip_id"]] + 1) ** 2 for clip in selection),
                    sequence,
                    selection,
                    similarity,
                )
            )
    if not candidates:
        return None
    _, _, _, sequence, selection, similarity = min(candidates)
    return selection, sequence, similarity


def _timeline(
    version_number: int,
    selection: tuple[dict, ...],
    segments: list[tuple[str, int, int]],
    fingerprint: str,
    template: dict,
    similarity: float,
    voice_fingerprint: str,
    music: Optional[dict],
) -> dict:
    clip_ids = tuple(clip["clip_id"] for clip in selection)
    version_id = f"version_{version_number:03d}"
    timeline_segments = []
    for index, (clip, (_, start_us, end_us)) in enumerate(zip(selection, segments), 1):
        source_end = min(round(float(clip["duration"]) * 1_000_000), end_us - start_us)
        timeline_segments.append(
            {
                "segment_id": f"segment_{index:03d}",
                "source_range": {"start_us": 0, "end_us": source_end},
                "timeline_range": {"start_us": start_us, "end_us": end_us},
                "volume": 1.0,
                "transform": {
                    "x": 0.0,
                    "y": 0.0,
                    "scale_x": 1.0,
                    "scale_y": 1.0,
                    "rotation_deg": 0.0,
                },
                "provenance": {
                    "source_id": clip["clip_id"],
                    "source_fingerprint": str(clip.get("sha256", clip["clip_id"])),
                },
            }
        )
    canvas = template.get("canvas", {"width": 1080, "height": 1920})
    duration_us = segments[-1][2]
    tracks = [
        {"track_id": "video_001", "type": "video", "segments": timeline_segments},
        {
            "track_id": "voice_001",
            "type": "voice",
            "segments": [
                {
                    "segment_id": "voice_001",
                    "source_range": {"start_us": 0, "end_us": duration_us},
                    "timeline_range": {"start_us": 0, "end_us": duration_us},
                    "volume": 1.0,
                    "transform": {
                        "x": 0.0,
                        "y": 0.0,
                        "scale_x": 1.0,
                        "scale_y": 1.0,
                        "rotation_deg": 0.0,
                    },
                    "provenance": {
                        "source_id": "audio/voice.wav",
                        "source_fingerprint": voice_fingerprint,
                    },
                }
            ],
        },
    ]
    if music:
        source_start_us = round(float(music["source_start"]) * 1_000_000)
        tracks.append(
            {
                "track_id": "music_001",
                "type": "music",
                "segments": [
                    {
                        "segment_id": "music_001",
                        "source_range": {
                            "start_us": source_start_us,
                            "end_us": source_start_us + duration_us,
                        },
                        "timeline_range": {"start_us": 0, "end_us": duration_us},
                        "volume": 0.18,
                        "transform": {
                            "x": 0.0,
                            "y": 0.0,
                            "scale_x": 1.0,
                            "scale_y": 1.0,
                            "rotation_deg": 0.0,
                        },
                        "provenance": {
                            "source_id": music["file"],
                            "source_fingerprint": music["sha256"],
                        },
                    }
                ],
            }
        )
    return {
        "version": "1.0",
        "video_id": version_id,
        "seed": int(hashlib.sha256(f"{fingerprint}:{version_number}".encode()).hexdigest()[:16], 16),
        "template_id": str(template.get("template_id", "remix")),
        "input_fingerprint": fingerprint,
        "canvas": {"width": canvas["width"], "height": canvas["height"]},
        "duration_us": duration_us,
        "tracks": tracks,
        "selection_signature": json.dumps(clip_ids, separators=(",", ":")),
        "similarity": similarity,
    }


def _edit_inputs(job_dir: Path) -> tuple[dict, dict, dict, dict, dict, dict]:
    job = load_job(job_dir)
    job_id = job["job_id"]
    materials = _read_v2_artifact(
        job_dir, "artifacts/01_research/materials.json",
        "materials-v2.schema.json", "materials", job_id,
    )
    scene_plan = _read_v2_artifact(
        job_dir, "artifacts/04_scene_plan/scene_plan.json",
        "scene-plan.schema.json", "scene_plan", job_id,
    )
    assets = _read_v2_artifact(
        job_dir, "artifacts/05_assets_audio/asset_manifest.json",
        "asset-manifest.schema.json", "asset_manifest", job_id,
    )
    timings = _read_v2_object(
        job_file(job_dir, "artifacts/05_assets_audio/timings.json"), "timings.json"
    )
    timing_schema = _read_v2_object(
        Path(__file__).resolve().parents[3] / "schemas/timings-v2.schema.json", "timings schema"
    )
    if not schema_matches(timings, timing_schema):
        raise ValueError("invalid timings.json")
    manifest = _read_v2_object(job_file(job_dir, "inputs/manifest.json"), "manifest.json")
    sources = manifest.get("sources")
    manifest_schema = _read_v2_object(
        Path(__file__).resolve().parents[3] / "schemas/input-manifest.schema.json", "manifest schema"
    )
    if (
        manifest.get("job_id") != job_id
        or not schema_matches(manifest, manifest_schema)
        or not isinstance(sources, list)
    ):
        raise ValueError("invalid manifest.json")
    if scene_plan.get("target_duration_us") != timings.get("duration_us"):
        raise ValueError("scene plan and timings duration mismatch")
    if job.get("target_duration_us") not in (None, timings["duration_us"]):
        raise ValueError("job and timings duration mismatch")
    job = {**job, "target_duration_us": timings["duration_us"]}
    for asset in assets["assets"]:
        path = regular_file(job_file(job_dir, asset["file"]), asset["asset_id"])
        if path.stat().st_size != asset["size_bytes"] or sha256_path(path) != asset["sha256"]:
            raise ValueError(f"asset integrity mismatch: {asset['asset_id']}")
    for source in sources:
        verified_manifest_file(source, "source")
    return job, materials, scene_plan, timings, assets, manifest


def _edit_fingerprint(job_dir: Path, inputs: tuple[dict, ...], mode: str, count: int) -> str:
    digest = hashlib.sha256()
    for relative in (
        "job.json", "inputs/manifest.json", "artifacts/01_research/materials.json",
        "artifacts/04_scene_plan/scene_plan.json", "artifacts/05_assets_audio/timings.json",
        "artifacts/05_assets_audio/asset_manifest.json",
    ):
        digest.update(regular_file(job_file(job_dir, relative), relative).read_bytes())
    for asset in inputs[4]["assets"]:
        digest.update(regular_file(job_file(job_dir, asset["file"]), asset["asset_id"]).read_bytes())
    for source in inputs[5]["sources"]:
        digest.update(source["sha256"].encode("ascii"))
    digest.update(f"{mode}:{count}".encode())
    return digest.hexdigest()


def _eligible_edit_candidates(candidates: list, category: str, duration_us: int) -> list[dict]:
    return sorted(
        (
            {**item, "clip_id": item["candidate_id"]}
            for item in candidates
            if item.get("primary_use") == category
            and item.get("selection_status") != "ineligible"
            and isinstance(item.get("quality_score"), (int, float))
            and not isinstance(item["quality_score"], bool)
            and item["quality_score"] >= 70
            and isinstance(item.get("duration_us"), int)
            and not isinstance(item["duration_us"], bool)
            and item["duration_us"] >= duration_us
            and isinstance(item.get("width"), int)
            and isinstance(item.get("height"), int)
            and item["height"] > item["width"]
            and "product_mismatch" not in item.get("risk_labels", [])
        ),
        key=lambda item: item["candidate_id"],
    )


def _edit_candidate_pools(candidates: list, scenes: list[dict]) -> list[list[dict]]:
    by_id = {item.get("candidate_id"): item for item in candidates if isinstance(item, dict)}
    pools = []
    for scene in scenes:
        baseline = by_id.get(scene["candidate_id"])
        if baseline is None:
            raise ValueError(f"unknown scene candidate: {scene['candidate_id']}")
        duration_us = scene["timeline_range"]["end_us"] - scene["timeline_range"]["start_us"]
        pool = _eligible_edit_candidates(candidates, baseline["primary_use"], duration_us)
        preferred = next((item for item in pool if item["candidate_id"] == baseline["candidate_id"]), None)
        if preferred is not None:
            pool = [preferred, *(item for item in pool if item is not preferred)]
        pools.append(pool)
    if not all(pools):
        raise ValueError("planner found 0 valid variants under current constraints")
    return pools


def _balanced_edit_selections(
    pools: list[list[dict]], count: int,
) -> list[tuple[tuple[dict, ...], float]]:
    usage = {item["candidate_id"]: 0 for pool in pools for item in pool}
    accepted, sequences, signatures = [], [], set()
    candidate_space = prod(map(len, pools))
    limit = min(10_000, max(count * 10, min(map(len, pools)) ** 3))
    for candidate_number in range(limit):
        selection = _selection_for(pools, usage, candidate_number)
        result = _accept_selection(selection, sequences, signatures)
        if result is None:
            continue
        sequence, similarity = result
        accepted.append((selection, similarity))
        sequences.append(sequence)
        signatures.add(sequence)
        for item in selection:
            usage[item["candidate_id"]] += 1
        if len(accepted) == count:
            break
    while len(accepted) < count and candidate_space <= 10_000:
        fallback = _fallback_selection(pools, usage, sequences, signatures)
        if fallback is None:
            break
        selection, sequence, similarity = fallback
        accepted.append((selection, similarity))
        sequences.append(sequence)
        signatures.add(sequence)
        for item in selection:
            usage[item["candidate_id"]] += 1
    if len(accepted) != count:
        raise ValueError(f"planner found {len(accepted)} valid variants under current constraints")
    return accepted


def _identity_transform() -> dict:
    return {"x": 0.0, "y": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation_deg": 0.0}


def _edit_timeline(
    job: dict, fingerprint: str, mode: str, variant_number: int,
    selection: tuple[dict, ...], scenes: list[dict], assets: dict, similarity: float,
) -> dict:
    variant_id = f"version_{variant_number:03d}"
    source_hashes = {
        item["source_id"]: item["sha256"] for item in assets["source_manifest"]
    }
    video_segments = []
    for scene, candidate in zip(scenes, selection):
        duration_us = scene["timeline_range"]["end_us"] - scene["timeline_range"]["start_us"]
        video_segments.append({
            "segment_id": scene["scene_id"],
            "source_range": {
                "start_us": candidate["start_us"],
                "end_us": candidate["start_us"] + duration_us,
            },
            "timeline_range": dict(scene["timeline_range"]), "volume": 1.0,
            "transform": _identity_transform(),
            "provenance": {
                "source_id": candidate["source_id"],
                "source_fingerprint": source_hashes[candidate["source_id"]],
                "candidate_id": candidate["candidate_id"],
                "operation": mode,
            },
        })
    tracks = [{"track_id": "video_001", "type": "video", "segments": video_segments}]
    asset_kinds = (("voice", "voice_001", 1.0), ("music", "music_001", 0.18), ("caption", "caption_001", 1.0))
    for kind, track_id, volume in asset_kinds:
        asset = next((item for item in assets["assets"] if item.get("kind") == kind), None)
        if asset is None:
            if kind == "voice":
                raise ValueError("asset manifest has no voice")
            continue
        duration_us = job["target_duration_us"]
        source_start_us = asset.get("source_start_us", 0)
        tracks.append({
            "track_id": track_id, "type": kind,
            "segments": [{
                "segment_id": asset["asset_id"],
                "source_range": {"start_us": source_start_us, "end_us": source_start_us + duration_us},
                "timeline_range": {"start_us": 0, "end_us": duration_us},
                "volume": volume, "transform": _identity_transform(),
                "provenance": {"source_id": asset["file"], "source_fingerprint": asset["sha256"]},
            }],
        })
    signature = tuple(item["candidate_id"] for item in selection)
    return {
        "version": "2.0", "video_id": variant_id,
        "seed": int(hashlib.sha256(f"{fingerprint}:{variant_number}".encode()).hexdigest()[:16], 16),
        "template_id": "material_swap", "input_fingerprint": fingerprint,
        "canvas": dict(job["canvas"]), "duration_us": job["target_duration_us"], "tracks": tracks,
        "selection_signature": json.dumps(signature, separators=(",", ":")),
        "similarity": similarity, "mode": mode, "edit_decision_id": f"decision_{variant_number:03d}",
        "locks": {"script": True, "voice": mode != "voice_variant", "timings": True, "packaging": mode != "package_variant"},
    }


def _json_bytes(payload: dict) -> bytes:
    return (json.dumps(payload, indent=2) + "\n").encode("utf-8")


def _cached_edit_batch(
    job_dir: Path, inputs: tuple[dict, ...], fingerprint: str, count: int, mode: str,
) -> Optional[dict]:
    try:
        batch_path = job_file(job_dir, "artifacts/06_edit/batch_manifest.json")
        edit_path = job_file(job_dir, "artifacts/06_edit/edit_decisions.json")
        batch = _read_v2_object(batch_path, "batch_manifest.json")
        edit = _read_v2_object(edit_path, "edit_decisions.json")
        root = Path(__file__).resolve().parents[3] / "schemas"
        batch_schema = _read_v2_object(root / "remix-batch.schema.json", "batch schema")
        edit_schema = _read_v2_object(root / "edit-decisions.schema.json", "edit decisions schema")
        timeline_schema = _read_v2_object(root / "timeline.schema.json", "timeline schema")
        if not schema_matches(batch, batch_schema) or not schema_matches(edit, edit_schema):
            return None
        if any(value != expected for value, expected in (
            (batch.get("job_id"), inputs[0]["job_id"]),
            (batch.get("input_fingerprint"), fingerprint), (batch.get("requested_count"), count),
            (batch.get("mode"), mode), (edit.get("job_id"), inputs[0]["job_id"]),
            (edit.get("input_fingerprint"), fingerprint), (edit.get("requested_count"), count),
            (edit.get("mode"), mode),
        )):
            return None
        if batch["edit_decisions"] != {
            "path": "artifacts/06_edit/edit_decisions.json", "sha256": sha256_path(edit_path),
        }:
            return None
        variants = batch["variants"]
        references = batch["decisions"]
        decisions = edit["decisions"]
        if (
            len(variants) != count or len(set(variants)) != count
            or [item["variant_id"] for item in references] != variants
            or [item["variant_id"] for item in decisions] != variants
        ):
            return None
        assets = {item["file"]: item for item in inputs[4]["assets"]}
        candidates = {}
        for candidate in inputs[1].get("candidates", []):
            candidate_id = candidate.get("candidate_id")
            if candidate_id in candidates:
                return None
            candidates[candidate_id] = candidate
        baseline_scenes = inputs[2]["scenes"]
        baseline_by_id = {}
        for scene in baseline_scenes:
            scene_id = scene.get("scene_id")
            if scene_id in baseline_by_id:
                return None
            baseline_by_id[scene_id] = scene
        sources = {}
        for source in inputs[5]["sources"]:
            source_id = source.get("source_id")
            if source_id in sources:
                return None
            sources[source_id] = source
        expected = _balanced_edit_selections(
            _edit_candidate_pools(inputs[1].get("candidates", []), baseline_scenes), count
        )
        expected_sequences = [
            tuple(item["candidate_id"] for item in selection)
            for selection, _similarity in expected
        ]
        observed_sequences = []
        observed_signatures = set()
        for variant_index, (reference, decision) in enumerate(zip(references, decisions)):
            if reference["decision_id"] != decision["decision_id"]:
                return None
            timeline_path = job_file(job_dir, reference["timeline_path"])
            if sha256_path(regular_file(timeline_path, "timeline")) != reference["timeline_sha256"]:
                return None
            timeline = _read_v2_object(timeline_path, "timeline.json")
            if not schema_matches(timeline, timeline_schema) or any((
                timeline.get("video_id") != reference["variant_id"],
                timeline.get("edit_decision_id") != decision["decision_id"],
                timeline.get("input_fingerprint") != fingerprint,
                timeline.get("mode") != mode,
                timeline.get("selection_signature") != decision["selection_signature"],
                timeline.get("locks") != edit["locks"],
            )):
                return None
            video = next((track for track in timeline["tracks"] if track["type"] == "video"), None)
            if video is None or len(video["segments"]) != len(decision["scenes"]):
                return None
            if [scene.get("scene_id") for scene in decision["scenes"]] != [
                scene["scene_id"] for scene in baseline_scenes
            ]:
                return None
            selection = []
            for segment, scene in zip(video["segments"], decision["scenes"]):
                provenance = segment["provenance"]
                baseline = baseline_by_id.get(scene.get("scene_id"))
                candidate = candidates.get(scene.get("candidate_id"))
                if not isinstance(baseline, dict) or not isinstance(candidate, dict):
                    return None
                baseline_candidate = candidates.get(baseline.get("candidate_id"))
                source = sources.get(candidate.get("source_id"))
                if not isinstance(baseline_candidate, dict) or not isinstance(source, dict):
                    return None
                selection.append(candidate["candidate_id"])
                duration_us = (
                    baseline["timeline_range"]["end_us"]
                    - baseline["timeline_range"]["start_us"]
                )
                expected_reason = (
                    f"eligible {candidate['primary_use']} candidate; "
                    f"quality {candidate['quality_score']}; balanced deterministic selection"
                )
                if any((
                    scene["timeline_range"] != baseline["timeline_range"],
                    not _eligible_edit_candidates(
                        [candidate], baseline_candidate.get("primary_use", ""),
                        duration_us,
                    ),
                    scene.get("source_id") != candidate.get("source_id"),
                    scene["source_range"].get("start_us") < candidate.get("start_us", 0),
                    scene["source_range"].get("end_us") > candidate.get("end_us", 0),
                    segment["segment_id"] != scene["scene_id"],
                    segment["source_range"] != scene["source_range"],
                    segment["timeline_range"] != scene["timeline_range"],
                    provenance.get("candidate_id") != scene["candidate_id"],
                    provenance.get("source_id") != scene["source_id"],
                    provenance.get("source_fingerprint") != source.get("sha256"),
                    scene.get("risk_labels") != list(candidate.get("risk_labels", [])),
                    scene.get("selection_reason") != expected_reason,
                )):
                    return None
            selection = tuple(selection)
            expected_signature = json.dumps(
                selection, separators=(",", ":")
            )
            actual_similarity = max(
                (sequence_similarity(selection, prior) for prior in observed_sequences),
                default=0.0,
            )
            if any((
                len(selection) != len(set(selection)),
                selection in observed_signatures,
                selection != expected_sequences[variant_index],
                actual_similarity > 0.80,
                not isclose(actual_similarity, decision.get("similarity"), rel_tol=0.0, abs_tol=1e-12),
                not isclose(actual_similarity, timeline.get("similarity"), rel_tol=0.0, abs_tol=1e-12),
                not isclose(actual_similarity, expected[variant_index][1], rel_tol=0.0, abs_tol=1e-12),
                decision["selection_signature"] != expected_signature,
            )):
                return None
            observed_sequences.append(selection)
            observed_signatures.add(selection)
            for track in timeline["tracks"]:
                if track["type"] == "video":
                    continue
                for segment in track["segments"]:
                    provenance = segment["provenance"]
                    asset = assets.get(provenance.get("source_id"))
                    if asset is None or provenance.get("source_fingerprint") != asset["sha256"]:
                        return None
        return batch
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None


def _publish_edit_group(job_dir: Path, payloads: list[tuple[str, dict]]) -> None:
    staging = Path(tempfile.mkdtemp(prefix=".edit-publish-", dir=job_dir))
    staged, backups, published = [], {}, []
    try:
        for index, (relative, payload) in enumerate(payloads):
            path = staging / "new" / f"{index:03d}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(_json_bytes(payload))
            target = job_file(job_dir, relative)
            if target.is_file():
                backup = staging / "old" / f"{index:03d}.json"
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup)
                backups[target] = backup
            staged.append((path, target))
        for source, target in staged:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, target)
            published.append(target)
    except Exception:
        for target in reversed(published):
            backup = backups.get(target)
            if backup is None:
                target.unlink(missing_ok=True)
            else:
                os.replace(backup, target)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def plan_edit(job_dir: Path, count: int, mode: str = "material_swap") -> dict:
    """Plan V2 Edit Decisions completely before atomically publishing files."""
    if isinstance(count, bool) or not isinstance(count, int) or not 5 <= count <= 100:
        raise ValueError("count must be in 5..100")
    inputs = _edit_inputs(Path(job_dir))
    job, materials, scene_plan, timings, asset_manifest, manifest = inputs
    supported_modes = {"material_swap", "voice_variant", "music_variant", "package_variant"}
    configured = job.get("extensions", {}).get("variant_modes", {})
    mode_config = configured.get(mode) if isinstance(configured, dict) else None
    if mode not in supported_modes or (
        mode != "material_swap"
        and (not isinstance(mode_config, dict) or mode_config.get("approved") is not True)
    ):
        raise ValueError("variant mode is not approved")
    if mode != "material_swap":
        raise ValueError("variant mode is not implemented")
    fingerprint = _edit_fingerprint(Path(job_dir), inputs, mode, count)
    existing = job_file(job_dir, "artifacts/06_edit/batch_manifest.json")
    cached = _cached_edit_batch(Path(job_dir), inputs, fingerprint, count, mode)
    if cached is not None:
        return cached

    candidates = materials.get("candidates", [])
    scenes = scene_plan["scenes"]
    pools = _edit_candidate_pools(candidates, scenes)
    try:
        accepted = _balanced_edit_selections(pools, count)
    except ValueError as error:
        raise ValueError(f"requested {count}; {error}") from error

    source_manifest = manifest["sources"]
    source_ids = {item.get("source_id") for item in source_manifest}
    if any(item["source_id"] not in source_ids for selection, _ in accepted for item in selection):
        raise ValueError("selected source is not in formal manifest")
    timeline_assets = {"assets": asset_manifest["assets"], "source_manifest": source_manifest}
    timelines = [
        _edit_timeline(job, fingerprint, mode, index, selection, scenes, timeline_assets, similarity)
        for index, (selection, similarity) in enumerate(accepted, 1)
    ]
    decisions = []
    for timeline, (selection, similarity) in zip(timelines, accepted):
        decisions.append({
            "decision_id": timeline["edit_decision_id"], "variant_id": timeline["video_id"],
            "selection_signature": timeline["selection_signature"], "similarity": similarity,
            "scenes": [{
                "scene_id": scene["scene_id"], "candidate_id": item["candidate_id"],
                "source_id": item["source_id"],
                "source_range": segment["source_range"], "timeline_range": dict(scene["timeline_range"]),
                "selection_reason": f"eligible {item['primary_use']} candidate; quality {item['quality_score']}; balanced deterministic selection",
                "risk_labels": list(item.get("risk_labels", [])),
            } for scene, item, segment in zip(scenes, selection, timeline["tracks"][0]["segments"])],
        })
    previous_path = job_file(job_dir, "artifacts/06_edit/edit_decisions.json")
    try:
        previous_revision = _read_v2_object(previous_path, "edit_decisions.json").get("revision", 0)
    except ValueError:
        previous_revision = 0
    revision = previous_revision + 1 if isinstance(previous_revision, int) else 1
    artifact = {
        "schema_version": "1.0.0", "artifact_id": "edit_decisions", "job_id": job["job_id"],
        "revision": revision, "generated_at": utc_now(),
        "produced_by": {"stage": "06_edit", "module": "tiktok-smart-remixer", "version": "2.0.0"},
        "input_refs": [
            {"ref_type": "artifact", "ref_id": "scene_plan", "revision": scene_plan["revision"]},
            {"ref_type": "artifact", "ref_id": "asset_manifest", "revision": asset_manifest["revision"]},
        ],
        "extensions": {}, "version": "1.0", "mode": mode, "requested_count": count,
        "input_fingerprint": fingerprint,
        "seed": int(hashlib.sha256(fingerprint.encode()).hexdigest()[:16], 16),
        "locks": timelines[0]["locks"], "decisions": decisions,
    }
    schema = _read_v2_object(Path(__file__).resolve().parents[3] / "schemas/edit-decisions.schema.json", "edit decisions schema")
    if not schema_matches(artifact, schema):
        raise ValueError("schema validation failed: edit-decisions.schema.json")
    root = Path(__file__).resolve().parents[3] / "schemas"
    timeline_schema = _read_v2_object(root / "timeline.schema.json", "timeline schema")
    if any(not schema_matches(timeline, timeline_schema) for timeline in timelines):
        raise ValueError("schema validation failed: timeline.schema.json")
    timeline_references = [{
        "decision_id": timeline["edit_decision_id"], "variant_id": timeline["video_id"],
        "timeline_path": f"renders/variants/{timeline['video_id']}/timeline.json",
        "timeline_sha256": hashlib.sha256(_json_bytes(timeline)).hexdigest(),
    } for timeline in timelines]
    batch = {
        "version": "2.0", "run_id": f"edit_{fingerprint[:12]}_{count:03d}",
        "job_id": job["job_id"], "requested_count": count, "input_fingerprint": fingerprint,
        "variants": [item["video_id"] for item in timelines],
        "mode": mode, "status": "pending", "decisions": timeline_references,
        "edit_decisions": {
            "path": "artifacts/06_edit/edit_decisions.json",
            "sha256": hashlib.sha256(_json_bytes(artifact)).hexdigest(),
        },
    }
    batch_schema = _read_v2_object(root / "remix-batch.schema.json", "batch schema")
    if not schema_matches(batch, batch_schema):
        raise ValueError("schema validation failed: remix-batch.schema.json")
    payloads = [
        *( (reference["timeline_path"], timeline) for reference, timeline in zip(timeline_references, timelines) ),
        ("artifacts/06_edit/edit_decisions.json", artifact),
        ("artifacts/06_edit/batch_manifest.json", batch),
        ("artifacts/06_edit/schemas/edit-decisions.schema.json", schema),
        ("artifacts/06_edit/schemas/timeline.schema.json", timeline_schema),
        ("artifacts/06_edit/schemas/remix-batch.schema.json", batch_schema),
    ]
    _publish_edit_group(Path(job_dir), payloads)
    return batch


def run_edit_stage(job_dir: Path) -> dict:
    """Run formal Stage 6 and return schema-bound workflow evidence."""
    job_dir = Path(job_dir)
    job = load_job(job_dir)
    count = job.get("variant_count")
    if isinstance(count, bool) or not isinstance(count, int) or not 5 <= count <= 100:
        audio_template = job.get("templates", {}).get("audio")
        template = _read_v2_object(job_file(job_dir, audio_template), "audio template") if isinstance(audio_template, str) else {}
        count = template.get("variant_count")
    if isinstance(count, bool) or not isinstance(count, int) or not 5 <= count <= 100:
        raise ValueError("variant count must be in 5..100")
    mode = job.get("extensions", {}).get("edit_mode", "material_swap")
    if not isinstance(mode, str):
        raise ValueError("invalid edit mode")
    batch = plan_edit(job_dir, count, mode)
    edit_path = job_file(job_dir, "artifacts/06_edit/edit_decisions.json")
    edit = _read_v2_object(edit_path, "edit_decisions.json")
    outputs = [
        {"artifact_id": "edit_decisions", "revision": edit["revision"], "path": "artifacts/06_edit/edit_decisions.json", "sha256": sha256_path(edit_path)},
        {"artifact_id": "batch_manifest", "revision": edit["revision"], "path": "artifacts/06_edit/batch_manifest.json", "sha256": sha256_path(job_file(job_dir, "artifacts/06_edit/batch_manifest.json"))},
    ]
    outputs.extend({
        "artifact_id": f"timeline_{variant_id}", "revision": edit["revision"],
        "path": f"renders/variants/{variant_id}/timeline.json",
        "sha256": sha256_path(job_file(job_dir, f"renders/variants/{variant_id}/timeline.json")),
    } for variant_id in batch["variants"])
    schema_for = {
        "artifacts/06_edit/edit_decisions.json": "edit-decisions.schema.json",
        "artifacts/06_edit/batch_manifest.json": "remix-batch.schema.json",
    }
    evidence = []
    for output in outputs:
        schema_name = schema_for.get(output["path"], "timeline.schema.json")
        schema_path = f"artifacts/06_edit/schemas/{schema_name}"
        evidence.append({
            "path": output["path"], "sha256": output["sha256"],
            "schema_path": schema_path,
            "schema_sha256": sha256_path(job_file(job_dir, schema_path)),
            "media": "not_applicable",
        })
    report_path = job_file(job_dir, "reviews/gate_05/06_edit.validation.json")
    atomic_write_json(report_path, {"stage_id": "06_edit", "status": "passed", "outputs": evidence})
    return {
        "status": "completed", "outputs": outputs,
        "validation": {
            "status": "passed", "report_path": "reviews/gate_05/06_edit.validation.json",
            "report_sha256": sha256_path(report_path),
        },
    }


def plan_batch(job_dir: Path, count: int) -> dict:
    if isinstance(count, bool) or not isinstance(count, int) or not 5 <= count <= 100:
        raise ValueError("count must be in 5..100")
    fingerprint = fingerprint_inputs(job_dir)
    materials, script, timings, template, music_plan = _load_inputs(job_dir)
    if script.get("approved") is not True:
        raise ValueError("script is not approved")
    storyboard_path = job_dir / "scripts" / "storyboard_plan.json"
    if storyboard_path.is_file():
        segments, preferred = _storyboard_plan(
            json.loads(storyboard_path.read_text(encoding="utf-8")),
            timings,
        )
    else:
        segments = _segment_plan(script, timings)
        preferred = [None] * len(segments)
    voice_fingerprint = hashlib.sha256((job_dir / "audio" / "voice.wav").read_bytes()).hexdigest()
    music_variants = validate_music_variants(music_plan)
    pools = []
    for (category, start, end), preferred_clip_id in zip(segments, preferred):
        pool = _eligible_clips(
            job_dir, materials.get("clips", []), category, (end - start) / 1_000_000
        )
        if preferred_clip_id is not None:
            preferred_clip = next(
                (clip for clip in pool if clip["clip_id"] == preferred_clip_id),
                None,
            )
            if preferred_clip is None:
                raise ValueError(
                    f"approved storyboard clip is not eligible: {preferred_clip_id}"
                )
            pool = [preferred_clip, *(clip for clip in pool if clip is not preferred_clip)]
        pools.append(pool)
    if not all(pools):
        raise ValueError(
            f"requested {count}; planner found 0 valid variants under current constraints"
        )

    usage = {clip["clip_id"]: 0 for pool in pools for clip in pool}
    accepted = []
    sequences = []
    signatures = set()
    candidate_space = prod(map(len, pools))
    # ponytail: try at most 10,000 balanced candidates; add a search solver only if larger pools need proof.
    if candidate_space > 10_000:
        candidate_limit = min(10_000, max(count * 10, min(map(len, pools)) ** 3))
        for candidate_number in range(candidate_limit):
            selection = _selection_for(pools, usage, candidate_number)
            accepted_selection = _accept_selection(selection, sequences, signatures)
            if accepted_selection is None:
                continue
            sequence, similarity = accepted_selection
            version_number = len(accepted) + 1
            music = _selected_music(job_dir, music_variants, version_number, segments[-1][2])
            accepted.append(_timeline(version_number, selection, segments, fingerprint, template, similarity, voice_fingerprint, music))
            sequences.append(sequence)
            signatures.add(sequence)
            for clip in selection:
                usage[clip["clip_id"]] += 1
            if len(accepted) == count:
                break
    while len(accepted) < count and candidate_space <= 10_000:
        fallback = _fallback_selection(pools, usage, sequences, signatures)
        if fallback is None:
            break
        selection, sequence, similarity = fallback
        version_number = len(accepted) + 1
        music = _selected_music(job_dir, music_variants, version_number, segments[-1][2])
        accepted.append(_timeline(version_number, selection, segments, fingerprint, template, similarity, voice_fingerprint, music))
        sequences.append(sequence)
        signatures.add(sequence)
        for clip in selection:
            usage[clip["clip_id"]] += 1
    if len(accepted) != count:
        raise ValueError(
            f"requested {count}; planner found {len(accepted)} valid variants under current constraints"
        )

    run_id = f"remix_{fingerprint[:12]}_{count:03d}"
    batch = {
        "version": "1.0",
        "run_id": run_id,
        "job_id": json.loads((job_dir / "job.json").read_text(encoding="utf-8"))["job_id"],
        "requested_count": count,
        "input_fingerprint": fingerprint,
        "versions": accepted,
        "status": "pending",
    }
    run_dir = job_dir / "render" / run_id
    for index, timeline in enumerate(accepted, 1):
        version_dir = run_dir / "versions" / f"version_{index:03d}"
        version_dir.mkdir(parents=True, exist_ok=True)
        (version_dir / "timeline.roughcut.json").write_text(
            json.dumps(timeline, indent=2) + "\n", encoding="utf-8"
        )
    (run_dir / "batch_manifest.json").write_text(
        json.dumps(batch, indent=2) + "\n", encoding="utf-8"
    )
    return batch
