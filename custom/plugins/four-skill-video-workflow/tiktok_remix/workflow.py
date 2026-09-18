"""Fixed, job-local runner for the V2 eight-stage workflow."""

import hashlib
import mimetypes
import json
import os
import socket
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import contextmanager
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlsplit

from .framework import (
    inspect_job as _legacy_inspect,
    job_format as _job_format,
    job_file as _job_file,
    load_job as _job,
    load_research_inputs as _research_inputs,
    regular_file as _regular_file,
    schema_matches as _schema_ok,
    sha256_path as _sha256,
    utc_now as _now,
)
from .io import atomic_write_json, atomic_write_text, validate_video_file
from .state import _require_approval_payload, checkpoint_path, read_approval, read_checkpoint, record_error, write_approval, write_checkpoint


STAGES = (
    ("01_research", (), "gate_01"),
    ("02_proposal", ("01_research",), None),
    ("03_script", ("01_research", "02_proposal"), "gate_02"),
    ("04_scene_plan", ("01_research", "03_script"), "gate_03"),
    ("05_assets_audio", ("03_script", "04_scene_plan"), "gate_04"),
    ("06_edit", ("04_scene_plan", "05_assets_audio"), None),
    ("07_compose", ("05_assets_audio", "06_edit"), "gate_05"),
    ("08_capcut_final", ("05_assets_audio", "06_edit", "07_compose"), "gate_06"),
)
_STAGE = {stage_id: (dependencies, gate_id) for stage_id, dependencies, gate_id in STAGES}
_CANDIDATE_INPUTS = {
    "02_proposal": "proposal.json",
    "03_script": "script.json",
    "04_scene_plan": "scene_plan.json",
    "05_assets_audio": "audio_plan.json",
}


def canonical_fingerprint(payload: dict) -> str:
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(data.encode("utf-8")).hexdigest()


def _preflight_start(job_dir: Path, job: dict) -> None:
    try:
        _research_inputs(job_dir, job)
    except ValueError as error:
        message = str(error)
        if message.startswith("source ") and message.endswith(" mismatch"):
            raise ValueError("source integrity mismatch") from error
        if message.startswith("reference ") and message.endswith(" mismatch"):
            raise ValueError("reference integrity mismatch") from error
        raise
    for name in ("runtimes", "templates"):
        values = job.get(name)
        if not isinstance(values, dict) or any(value is None for value in values.values()):
            raise ValueError(f"incomplete {name}")
    if any(not isinstance(value, str) or not value for value in job["runtimes"].values()): raise ValueError("invalid runtimes")
    try:
        if any(not isinstance(value, str) or not value or not _job_file(job_dir, value).is_file() for value in job["templates"].values()):
            raise ValueError("invalid templates")
    except ValueError as error:
        raise ValueError("invalid templates") from error


def _checkpoint(job_dir: Path, stage_id: str) -> Optional[dict]:
    try:
        return read_checkpoint(job_dir, stage_id)
    except FileNotFoundError:
        return None


def _checkpoint_sha256(job_dir: Path, stage_id: str) -> str:
    return _sha256(checkpoint_path(job_dir, stage_id))


def _stage_fingerprint(job_dir: Path, job: dict, stage_id: str) -> str:
    dependencies, _ = _STAGE[stage_id]
    upstream = []
    for dependency in dependencies:
        checkpoint = _checkpoint(job_dir, dependency)
        if checkpoint is None:
            raise ValueError(f"missing upstream checkpoint: {dependency}")
        upstream.extend(checkpoint["outputs"])
    inputs = []
    if stage_id == "01_research":
        for name in (
            "manifest.json", "references.json", "brief.json", "skill1-input.json",
            "product_intake.json", "product_facts.json", "claim_policy.json",
        ):
            path = job_dir / "inputs" / name
            if path.is_file():
                inputs.append({"path": f"inputs/{name}", "sha256": _sha256(path)})
    candidate_name = _CANDIDATE_INPUTS.get(stage_id)
    if candidate_name:
        candidate_path = _job_file(job_dir, f"inputs/{candidate_name}")
        if candidate_path.is_file():
            inputs.append({"path": f"inputs/{candidate_name}", "sha256": _sha256(candidate_path)})
    template_key = {
        "05_assets_audio": "audio", "07_compose": "packaging", "08_capcut_final": "capcut",
    }.get(stage_id)
    template = job.get("templates", {}).get(template_key) if template_key else None
    if isinstance(template, str):
        template = {"path": template, "sha256": _sha256(_job_file(job_dir, template))}
    runtime_keys = {
        "05_assets_audio": ("ffmpeg", "audio"),
        "06_edit": ("ffmpeg",),
        "07_compose": ("ffmpeg", "hyperframes", "packaging"),
        "08_capcut_final": ("capcut",),
    }.get(stage_id, ())
    runtime = {key: job.get("runtimes", {}).get(key) for key in runtime_keys}
    if stage_id == "07_compose":
        hyperframes = runtime.get("hyperframes")
        if isinstance(hyperframes, str) and Path(hyperframes).is_absolute():
            from .hyperframes_adapter import hyperframes_runtime_identity
            runtime["hyperframes"] = hyperframes_runtime_identity(hyperframes)
    if stage_id == "08_capcut_final" and isinstance(template, dict):
        try:
            profile = json.loads(_job_file(job_dir, template["path"]).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, KeyError, TypeError):
            profile = None
        if isinstance(profile, dict) and profile.get("version") == "1.0":
            from .capcut_adapter import capcut_runtime_identity, capcut_template_sha256
            identity = capcut_runtime_identity(profile.get("runtime", {}).get("requested_path"), profile.get("runtime", {}).get("node_path"))
            if identity != profile.get("runtime") or capcut_template_sha256(profile.get("template", {}).get("path")) != profile.get("template", {}).get("sha256"):
                raise ValueError("formal CapCut runtime or template changed")
            runtime["capcut"] = identity
    root = Path(__file__).parents[1]
    schema_names = ["checkpoint.schema.json", "artifact-base.schema.json"]
    if stage_id == "01_research":
        schema_names.extend((
            "input-manifest.schema.json", "reference-manifest.schema.json",
            "product-intake.schema.json", "product-facts-intake.schema.json",
            "claim-policy.schema.json", "skill1-input.schema.json",
            "skill1-handoff.schema.json", "asset-classification.schema.json",
            "classified-library.schema.json",
            "shot-manifest.schema.json", "purpose-match-index.schema.json",
            "replacement-pools.schema.json", "material-coverage.schema.json",
            "material-gap-report.schema.json",
            "selection-v3.schema.json", "product-facts-ref.schema.json",
            "source-manifest-v3.schema.json", "source-integrity.schema.json",
            "skill1-subgate-approval.schema.json",
        ))
    if stage_id == "02_proposal":
        schema_names.extend((
            "proposal.schema.json", "material-capability-summary.schema.json",
            "structure-routes.schema.json",
        ))
    if stage_id == "03_script":
        schema_names.extend(("script.schema.json", "fact-ledger.schema.json", "script-violation-report.schema.json"))
    if stage_id == "04_scene_plan":
        schema_names.extend((
            "scene-plan.schema.json", "variant-scene-plans.schema.json", "creative-intent.schema.json",
            "material-matching.schema.json", "skill1-feedback.schema.json", "reuse-report.schema.json",
        ))
    if stage_id == "05_assets_audio":
        schema_names.extend(("audio-plan.schema.json", "timings-v2.schema.json", "asset-manifest.schema.json"))
    if stage_id == "06_edit":
        schema_names.extend(("edit-decisions.schema.json", "timeline.schema.json", "remix-batch.schema.json"))
    if stage_id == "07_compose":
        schema_names.extend(("packaging.schema.json", "render-report.schema.json", "timeline.schema.json", "remix-batch.schema.json"))
    if stage_id == "08_capcut_final":
        schema_names.extend(("capcut-handoff.schema.json", "capcut-gui-evidence.schema.json", "final-review.schema.json"))
    schemas = {
        name: _sha256(root / "schemas" / name)
        for name in schema_names
        if (root / "schemas" / name).is_file()
    }
    return canonical_fingerprint({
        "stage_id": stage_id,
        "workflow_version": job.get("workflow_version"),
        "config": {key: job.get(key) for key in ("product_ref", "platform", "language", "canvas", "fps", "target_duration_us", "variant_count")},
        "upstream": upstream,
        "inputs": inputs,
        "template": template,
        "runtime": runtime,
        "schemas": schemas,
    })


def _gate_bindings(stage_id: str) -> tuple:
    if stage_id == "03_script":
        return ("02_proposal", "03_script")
    if stage_id == "07_compose":
        return ("06_edit", "07_compose")
    return (stage_id,)


def _gate_for(stage_id: str) -> Optional[str]:
    return _STAGE[stage_id][1]


def _valid_outputs(job_dir: Path, checkpoint: dict) -> bool:
    try:
        outputs = checkpoint["outputs"]
        validation = checkpoint["validation"]
        if not isinstance(outputs, list) or not outputs or validation.get("status") != "passed":
            return False
        report = _job_file(job_dir, validation["report_path"])
        if not report.is_file() or _sha256(report) != validation["report_sha256"]:
            return False
        evidence = json.loads(report.read_text(encoding="utf-8"))
        if evidence.get("stage_id") != checkpoint["stage_id"] or not isinstance(evidence.get("outputs"), list):
            return False
        if not all(isinstance(item, dict) for item in evidence["outputs"]):
            return False
        expected = [(item["path"], item["sha256"]) for item in outputs]
        reported = [(item.get("path"), item.get("sha256")) for item in evidence["outputs"]]
        if len(expected) != len(set(expected)) or len(reported) != len(set(reported)) or set(expected) != set(reported):
            return False
        by_path = {item["path"]: item for item in evidence["outputs"]}
        for output in outputs:
            path = _job_file(job_dir, output["path"])
            item = by_path.get(output["path"])
            if not path.is_file() or path.stat().st_size == 0 or _sha256(path) != output["sha256"] or item is None or item.get("sha256") != output["sha256"]:
                return False
            if path.suffix.lower() == ".json":
                data = json.loads(path.read_text(encoding="utf-8"))
                schema_path = _job_file(job_dir, item.get("schema_path"))
                if not schema_path.is_file():
                    return False
                schema = json.loads(schema_path.read_text(encoding="utf-8"))
                if _sha256(schema_path) != item.get("schema_sha256") or not _schema_ok(data, schema):
                    return False
            elif path.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".png", ".jpg", ".jpeg"}:
                if item.get("media") != "passed":
                    return False
                validate_video_file(path)
            elif path.suffix.lower() in {".mp3", ".wav", ".m4a"}:
                if item.get("media") != "passed" or subprocess.run(
                    ["ffprobe", "-v", "error", "-show_format", str(path)],
                    capture_output=True,
                ).returncode:
                    return False
            elif item.get("media") != "not_applicable": return False
            if any(path.parent.glob(path.name + ".partial.*")): return False
        return True
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return False


def _gate_six_handoff_ready(handoff: object) -> bool:
    """Accept only the five hash-bound deterministic CapCut drafts."""
    from .capcut_adapter import capcut_transition_scope

    verification = handoff.get("verification") if isinstance(handoff, dict) else None
    if not isinstance(verification, dict) or verification.get("deterministic_status") != "passed":
        return False
    variants = handoff.get("variants")
    if not isinstance(variants, list) or [item.get("variant_id") for item in variants if isinstance(item, dict)] != [
        f"version_{index:03d}" for index in range(1, 6)
    ]:
        return False
    try:
        capcut_transition_scope(handoff)
    except ValueError:
        return False
    return all(
        isinstance(item.get("draft_path"), str) and item["draft_path"]
        and all(isinstance(item.get(key), str) and len(item[key]) == 64 and set(item[key]) <= set("0123456789abcdef")
                for key in ("draft_sha256", "spec_sha256", "check_sha256"))
        for item in variants
    )


def _gate_six_checkpoint_ready(job_dir: Path, checkpoint: dict) -> bool:
    """Keep Gate 6 approval bound to the validated handoff artifact hash."""
    try:
        delivery_output = next((
            item for item in checkpoint.get("outputs", [])
            if isinstance(item, dict) and item.get("path") == "artifacts/08_capcut/delivery.json"
        ), None)
        if delivery_output is not None:
            delivery_path = _job_file(job_dir, delivery_output["path"])
            delivery = json.loads(delivery_path.read_text(encoding="utf-8"))
            final_path = _job_file(job_dir, delivery["final_video"]["path"])
            return (
                _sha256(delivery_path) == delivery_output.get("sha256")
                and delivery.get("mode") == "rendered_minimal"
                and delivery.get("status") == "awaiting_gate_06"
                and delivery.get("native_editor") == {"required": False, "status": "not_run"}
                and _sha256(final_path) == delivery["final_video"]["sha256"]
                and delivery.get("music", {}).get("status") in {"licensed", "explicit_voice_only"}
            )
        output = next(
            item for item in checkpoint.get("outputs", [])
            if isinstance(item, dict) and item.get("path") == "artifacts/08_capcut/handoff.json"
        )
        handoff_path = _job_file(job_dir, output["path"])
        handoff = json.loads(handoff_path.read_text(encoding="utf-8"))
        return _sha256(handoff_path) == output.get("sha256") and _gate_six_handoff_ready(handoff)
    except (OSError, ValueError, KeyError, TypeError, StopIteration, json.JSONDecodeError):
        return False


def _checked_approval(job_dir: Path, job: dict, gate_id: str) -> dict:
    approval = read_approval(job_dir, gate_id)
    parsed_gate, _ = _require_approval_payload(job_dir, approval)
    if (
        parsed_gate != gate_id
        or approval["job_id"] != job["job_id"]
        or approval["gate_id"] != gate_id
        or approval["approval_id"] != f"approval_{gate_id}"
    ):
        raise ValueError("approval does not belong to current job")
    return approval


def _valid_approval(job_dir: Path, stage_id: str, job: Optional[dict] = None) -> bool:
    gate_id = _gate_for(stage_id)
    if gate_id is None:
        return True
    try:
        job = _job(job_dir) if job is None else job
        approval = _checked_approval(job_dir, job, gate_id)
    except (FileNotFoundError, OSError, ValueError, KeyError, TypeError):
        return False
    expected = []
    for bound_stage in _gate_bindings(stage_id):
        checkpoint = _checkpoint(job_dir, bound_stage)
        if checkpoint is None:
            return False
        expected.append({
            "checkpoint_id": checkpoint["checkpoint_id"],
            "revision": checkpoint["revision"],
            "sha256": _checkpoint_sha256(job_dir, bound_stage),
        })
    try:
        review = _job_file(job_dir, approval.get("review_path"))
    except ValueError:
        return False
    refs = approval.get("checkpoint_refs")
    accepted = refs == expected or (stage_id == "06_edit" and refs == expected + [{"checkpoint_id": _checkpoint(job_dir, "07_compose")["checkpoint_id"], "revision": _checkpoint(job_dir, "07_compose")["revision"], "sha256": _checkpoint_sha256(job_dir, "07_compose")}])
    review_sha256 = approval.get("review_sha256")
    snapshot = job_dir / "reviews" / gate_id / "revisions" / f"review_{review_sha256}.html"
    bound_review_exists = (
        review.is_file() and _sha256(review) == review_sha256
    ) or (
        snapshot.is_file() and _sha256(snapshot) == review_sha256
    )
    constraints_current = True
    handoff_path = job_dir / "artifacts" / "08_capcut" / "handoff.json"
    current_outputs = (_checkpoint(job_dir, stage_id) or {}).get("outputs", [])
    native_handoff_current = any(
        isinstance(item, dict) and item.get("path") == "artifacts/08_capcut/handoff.json"
        for item in current_outputs
    )
    if stage_id == "08_capcut_final" and native_handoff_current and handoff_path.is_file():
        try:
            from .capcut_adapter import capcut_transition_scope
            handoff = json.loads(handoff_path.read_text(encoding="utf-8"))
            constraints_current = approval.get("constraints") == capcut_transition_scope(handoff)["scope_constraints"]
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            constraints_current = False
    return (
        approval.get("decision") == "approved"
        and approval.get("job_id") == job.get("job_id")
        and approval.get("gate_id") == gate_id
        and accepted
        and bound_review_exists
        and constraints_current
    )


def _snapshot_approved_review(job_dir: Path, job: dict, gate_id: str) -> None:
    """Preserve the immutable review bytes before a shared gate page is rebuilt."""
    try:
        approval = _checked_approval(job_dir, job, gate_id)
        review = _job_file(job_dir, approval["review_path"])
        digest = approval["review_sha256"]
    except (FileNotFoundError, OSError, ValueError, KeyError, TypeError):
        return
    if not isinstance(digest, str) or len(digest) != 64 or not review.is_file() or _sha256(review) != digest:
        return
    snapshot = job_dir / "reviews" / gate_id / "revisions" / f"review_{digest}.html"
    if snapshot.is_file():
        if _sha256(snapshot) != digest:
            raise ValueError("approval review snapshot mismatch")
        return
    atomic_write_text(snapshot, review.read_text(encoding="utf-8"))
    if _sha256(snapshot) != digest:
        raise ValueError("approval review snapshot mismatch")


def _valid_cache(job_dir: Path, job: dict, stage_id: str, checkpoint: dict) -> bool:
    return (
        checkpoint.get("job_id") == job.get("job_id") and checkpoint.get("status") in {"completed", "awaiting_approval", "approved"}
        and checkpoint.get("input_fingerprint") == _stage_fingerprint(job_dir, job, stage_id)
        and _valid_outputs(job_dir, checkpoint)
        and (stage_id != "08_capcut_final" or _gate_six_checkpoint_ready(job_dir, checkpoint))
        and _valid_approval(job_dir, stage_id, job)
    )


def _state_shape(payload: dict) -> bool:
    required = ("checkpoint_id", "job_id", "stage_id", "revision", "status", "input_fingerprint", "outputs", "validation", "error_ref")
    return isinstance(payload, dict) and all(key in payload for key in required) and isinstance(payload["validation"], dict) and all(key in payload["validation"] for key in ("status", "report_path", "report_sha256"))


def _require_current_state(job_dir: Path, job: dict, stage_id: str, checkpoint: Optional[dict]) -> None:
    if checkpoint is not None and (
        not _state_shape(checkpoint)
        or checkpoint.get("job_id") != job.get("job_id")
        or checkpoint.get("stage_id") != stage_id
    ):
        raise ValueError("checkpoint does not belong to current job")
    gate_id = _gate_for(stage_id)
    if gate_id is None:
        return
    try:
        _checked_approval(job_dir, job, gate_id)
    except FileNotFoundError:
        return


def _waiting_gate(job_dir: Path, job: dict, stage_id: str, checkpoint: dict) -> bool:
    gate_id = _gate_for(stage_id)
    try:
        approval = _checked_approval(job_dir, job, gate_id) if gate_id else None
    except FileNotFoundError:
        approval = None
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return (
        checkpoint.get("job_id") == job.get("job_id") and checkpoint.get("status") == "awaiting_approval"
        and checkpoint.get("input_fingerprint") == _stage_fingerprint(job_dir, job, stage_id)
        and _valid_outputs(job_dir, checkpoint)
        and (stage_id != "08_capcut_final" or _gate_six_checkpoint_ready(job_dir, checkpoint))
        and not _valid_approval(job_dir, stage_id, job)
    )


def _downstream_conflict(job_dir: Path, job: dict) -> Optional[tuple[str, str]]:
    """Return the first stage that advanced after an approval disappeared."""
    for stage_id, dependencies, _ in STAGES:
        try:
            checkpoint = _checkpoint(job_dir, stage_id)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            return None
        if checkpoint is None or checkpoint.get("status") == "pending":
            continue
        for dependency in dependencies:
            gate_id = _gate_for(dependency)
            if gate_id is None:
                continue
            try:
                dependency_checkpoint = _checkpoint(job_dir, dependency)
                current = (
                    dependency_checkpoint is not None
                    and _valid_outputs(job_dir, dependency_checkpoint)
                    and _valid_approval(job_dir, dependency, job)
                )
            except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
                current = False
            if not current:
                return stage_id, dependency
    return None


def _next_revision(checkpoint: Optional[dict]) -> int:
    return 1 if checkpoint is None else checkpoint["revision"] + 1


def _pending_checkpoint(job: dict, stage_id: str) -> dict:
    now = _now()
    return {
        "schema_version": "1.0.0", "checkpoint_id": f"checkpoint_{stage_id}",
        "job_id": job["job_id"], "stage_id": stage_id, "revision": 1,
        "status": "pending", "started_at": now, "finished_at": now,
        "input_fingerprint": canonical_fingerprint({"stage_id": stage_id, "pending": True}),
        "inputs": [], "outputs": [],
        "validation": {"status": "passed", "report_path": "reviews/gate_01/pending.json", "report_sha256": "0" * 64},
        "error_ref": None,
    }


def _mark_stale(job_dir: Path, checkpoint: dict) -> None:
    stale = dict(checkpoint)
    stale["revision"] += 1
    stale["status"] = "stale"
    write_checkpoint(job_dir, stale)


def _run_stage(job_dir: Path, job: dict, stage_id: str, stage_runners: dict) -> dict:
    runner = stage_runners.get(stage_id)
    if runner is None:
        raise ValueError(f"no runner for stage: {stage_id}")
    current = _checkpoint(job_dir, stage_id)
    started_at = _now()
    upstream = []
    for dependency in _STAGE[stage_id][0]:
        upstream.extend(_checkpoint(job_dir, dependency)["outputs"])
    running = {
        "schema_version": "1.0.0", "checkpoint_id": f"checkpoint_{stage_id}",
        "job_id": job["job_id"], "stage_id": stage_id, "revision": _next_revision(current),
        "status": "running", "started_at": started_at, "finished_at": started_at,
        "input_fingerprint": _stage_fingerprint(job_dir, job, stage_id),
        "inputs": [{key: output[key] for key in ("artifact_id", "revision", "sha256")} for output in upstream], "outputs": [],
        "validation": {"status": "passed", "report_path": "reviews/gate_01/running.json", "report_sha256": "0" * 64},
        "error_ref": None,
    }
    write_checkpoint(job_dir, running)
    transaction = None
    try:
        gate_id = _gate_for(stage_id)
        if gate_id:
            _snapshot_approved_review(job_dir, job, gate_id)
        result = runner(job_dir)
        if not isinstance(result, dict) or result.get("status") != "completed":
            raise ValueError(f"invalid runner result: {stage_id}")
        result = dict(result)
        transaction = result.pop("transaction", None)
        if transaction is not None and (
            stage_id != "01_research"
            or not isinstance(transaction, dict)
            or transaction.get("kind") != "research_group_v1"
        ):
            raise ValueError(f"invalid runner transaction: {stage_id}")
        outputs = result.get("outputs")
        validation = result.get("validation")
        if not isinstance(outputs, list) or not outputs or not isinstance(validation, dict):
            raise ValueError(f"invalid runner result: {stage_id}")
        if validation.get("status") != "passed":
            raise ValueError(f"invalid validation: {stage_id}")
        finished = dict(running)
        finished["revision"] += 1
        finished["status"] = "awaiting_approval" if _gate_for(stage_id) else "completed"
        finished["finished_at"] = _now()
        finished["outputs"] = outputs
        finished["validation"] = validation
        if not _valid_outputs(job_dir, finished):
            raise ValueError(f"invalid validation evidence: {stage_id}")
        gate_id = _gate_for(stage_id)
        if gate_id:
            if _job_file(job_dir, validation["report_path"]).parent != (job_dir / "reviews" / gate_id).resolve():
                raise ValueError(f"validation report must belong to gate: {gate_id}")
            from .review import _build_review
            _build_review(job_dir, gate_id, {stage_id: finished})
        write_checkpoint(job_dir, finished)
        if transaction is not None:
            from .materials import commit_research_transaction
            commit_research_transaction(job_dir, transaction)
        return finished
    except Exception as error:
        if transaction is not None:
            try:
                from .materials import rollback_research_transaction
                rollback_research_transaction(job_dir, transaction)
            except Exception as rollback_error:
                error = rollback_error
        _record_failure(job_dir, running, error)
        raise error


def _record_failure(job_dir: Path, checkpoint: dict, error: Exception) -> None:
    error_id = f"error_{checkpoint['stage_id']}_r{checkpoint['revision']}"
    diagnosis = None
    stdout = ""
    stderr = str(error)
    failure = getattr(error, "hyperframes_failure", None)
    if isinstance(failure, dict):
        bundle_relative = f"state/errors/{error_id}.hyperframes.json"
        bundle_path = _job_file(job_dir, bundle_relative)
        if bundle_path.exists():
            raise FileExistsError(bundle_relative)
        atomic_write_json(bundle_path, failure)
        diagnosis = f"hyperframes_failure_bundle:{bundle_relative}"
        commands = failure.get("commands")
        record = commands[-1] if isinstance(commands, list) and commands and isinstance(commands[-1], dict) else {}
        stdout = record.get("stdout") if isinstance(record.get("stdout"), str) else ""
        child_stderr = record.get("stderr") if isinstance(record.get("stderr"), str) else ""
        stderr = "\n".join(value for value in (child_stderr, str(error)) if value)
    record_error(job_dir, {
        "schema_version": "1.0.0", "error_id": error_id, "job_id": checkpoint["job_id"],
        "stage_id": checkpoint["stage_id"], "occurred_at": _now(), "command": ["workflow", checkpoint["stage_id"]],
        "exit_code": 1, "stdout_path": f"state/errors/{error_id}.stdout.log",
        "stderr_path": f"state/errors/{error_id}.stderr.log", "screenshot_paths": [],
        "diagnosis": diagnosis, "retry_of": None,
    }, stdout=stdout, stderr=stderr)
    failed = dict(checkpoint)
    failed["revision"] += 1
    failed["status"] = "failed"
    failed["error_ref"] = error_id
    write_checkpoint(job_dir, failed)


def _gate_result(stage_id: str, *, resumed_from: Optional[str] = None) -> dict:
    result = {"status": "awaiting_approval", "stage_id": stage_id, "gate_id": _gate_for(stage_id)}
    if resumed_from is not None:
        result["resumed_from"] = resumed_from
    return result


def _run_until_gate(job_dir: Path, job: dict, stage_runners: dict, *, resumed_from: Optional[str] = None) -> dict:
    conflict = _downstream_conflict(job_dir, job)
    if conflict:
        raise ValueError(f"downstream state conflict: {conflict[0]} advanced before {conflict[1]} was approved and current")
    for stage_id, _, gate_id in STAGES:
        checkpoint = _checkpoint(job_dir, stage_id)
        _require_current_state(job_dir, job, stage_id, checkpoint)
        if checkpoint is not None and _waiting_gate(job_dir, job, stage_id, checkpoint):
            return _gate_result(stage_id, resumed_from=resumed_from)
        if checkpoint is not None and _valid_cache(job_dir, job, stage_id, checkpoint):
            continue
        if checkpoint is None or checkpoint.get("status") != "running":
            if stage_id not in stage_runners:
                raise ValueError(f"no runner for stage: {stage_id}")
        if checkpoint is not None and checkpoint.get("status") == "running":
            _record_failure(job_dir, checkpoint, RuntimeError("process_interrupted"))
            checkpoint = _checkpoint(job_dir, stage_id)
            if checkpoint is not None and not _state_shape(checkpoint):
                return {"status": "blocked", "stage_id": stage_id, "gate_id": _gate_for(stage_id), "reason": "invalid checkpoint", "next_command": None}
            if _gate_for(stage_id):
                try:
                    _checked_approval(job_dir, job, _gate_for(stage_id))
                except FileNotFoundError:
                    pass
                except (OSError, ValueError, KeyError, TypeError):
                    return {"status": "blocked", "stage_id": stage_id, "gate_id": _gate_for(stage_id), "reason": "invalid approval", "next_command": None}
        if checkpoint is not None and checkpoint.get("status") not in {"pending", "failed", "stale", "running"}:
            _mark_stale(job_dir, checkpoint)
        if resumed_from is None:
            resumed_from = stage_id
        finished = _run_stage(job_dir, job, stage_id, stage_runners)
        if gate_id:
            return _gate_result(stage_id, resumed_from=resumed_from)
    return {"status": "workflow_completed", "stage_id": None, "gate_id": None, "resumed_from": resumed_from}


def _lock_path(job_dir: Path) -> Path:
    return _job_file(job_dir, "state/workflow.lock")


def _active_lock(path: Path) -> bool:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        pid = payload["pid"]
        host = payload["host"]
    except (OSError, ValueError, KeyError, TypeError):
        return True
    if host != socket.gethostname() or not isinstance(pid, int):
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextmanager
def _write_lock(job_dir: Path, command: str, job: dict):
    path = _lock_path(job_dir)
    if path.exists() and _active_lock(path):
        raise FileExistsError("active workflow lock")
    if path.exists():
        history = _job_file(job_dir, "state/history/locks")
        history.mkdir(parents=True, exist_ok=True)
        archived = _job_file(job_dir, f"state/history/locks/workflow.{_now().replace(':', '-')}.lock")
        os.replace(path, archived)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            descriptor = -1
            json.dump({"job_id": job["job_id"], "command": command, "host": socket.gethostname(), "pid": os.getpid(), "started_at": _now()}, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        yield
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        path.unlink(missing_ok=True)


def start(job_dir: Path, *, stage_runners: Optional[dict] = None) -> dict:
    job_dir = Path(job_dir)
    job = _job(job_dir)
    if not stage_runners or "01_research" not in stage_runners:
        raise ValueError("no runner for stage: 01_research")
    _preflight_start(job_dir, job)
    with _write_lock(job_dir, "start", job):
        if any((job_dir / "state" / name).exists() and ((job_dir / "state" / name).is_file() or any((job_dir / "state" / name).iterdir())) for name in ("checkpoints", "approvals", "errors", "events.jsonl", "decision_log.json")):
            raise ValueError("workflow already started; use resume")
        for stage_id, _, _ in STAGES:
            write_checkpoint(job_dir, _pending_checkpoint(job, stage_id))
        return _run_until_gate(job_dir, job, stage_runners or {})


def resume(job_dir: Path, *, stage_runners: Optional[dict] = None) -> dict:
    job_dir = Path(job_dir)
    job = _job(job_dir)
    with _write_lock(job_dir, "resume", job):
        return _run_until_gate(job_dir, job, stage_runners or {})


def resume_gate_one(job_dir: Path, handoff_path: Path, *, workers: int = 4) -> dict:
    """Resume one exact Gate 1 Job without silently falling back to a cold start."""
    from .materials import PREVIEW_CACHE_VERSION
    from .review import validate_review_page

    job_dir = Path(job_dir)
    if job_dir.is_symlink():
        raise ValueError("job directory must not be a symlink")
    job_dir = job_dir.resolve()
    handoff_path = Path(handoff_path).resolve()
    try:
        relative = handoff_path.relative_to(job_dir)
    except ValueError as error:
        raise ValueError("Gate 1 handoff must be job-local") from error
    if not relative.parts or relative.parts[0] != "state":
        raise ValueError("Gate 1 handoff must be under state")
    handoff = json.loads(_regular_file(handoff_path, "Gate 1 handoff").read_text(encoding="utf-8"))
    required = {
        "version", "mode", "job_id", "job_path", "gate_0_approval",
        "skill_1_plan", "checkpoint_status", "input_manifest_sha256",
        "preview_cache_version", "code_root",
    }
    if not isinstance(handoff, dict) or set(handoff) != required:
        raise ValueError("invalid Gate 1 handoff")
    if any(not isinstance(handoff[name], str) or not handoff[name] for name in required):
        raise ValueError("invalid Gate 1 handoff")
    job = _job(job_dir)
    code_root = Path(__file__).parents[1].resolve()
    checks = (
        (handoff["version"] == "1.0", "unsupported Gate 1 handoff version"),
        (handoff["mode"] == "warm_resume", "Gate 1 handoff is not warm resume"),
        (handoff["job_id"] == job["job_id"], "Gate 1 job id mismatch"),
        (Path(handoff["job_path"]).resolve() == job_dir, "Gate 1 job path mismatch"),
        (handoff["gate_0_approval"] == "approved", "Gate 0 is not approved"),
        (handoff["skill_1_plan"] in {"A", "B", "C"}, "invalid Skill 1 plan"),
        (handoff["preview_cache_version"] == PREVIEW_CACHE_VERSION, "preview cache version mismatch"),
        (Path(handoff["code_root"]).resolve() == code_root, "code root mismatch"),
        (_sha256(_job_file(job_dir, "inputs/manifest.json")) == handoff["input_manifest_sha256"], "input manifest mismatch"),
    )
    for passed, message in checks:
        if not passed:
            raise ValueError(message)
    checkpoint = _checkpoint(job_dir, "01_research")
    if checkpoint is None or checkpoint.get("status") != handoff["checkpoint_status"]:
        raise ValueError("Gate 1 checkpoint mismatch")
    if checkpoint["status"] != "awaiting_approval":
        raise ValueError("Gate 1 warm resume requires awaiting_approval")

    started = time.monotonic()
    result = resume(
        job_dir,
        stage_runners=default_stage_runners(preview_workers=workers),
    )
    resume_seconds = time.monotonic() - started
    if result.get("status") != "awaiting_approval" or result.get("gate_id") != "gate_01":
        raise ValueError("Gate 1 warm resume left the approval boundary")
    review = _job_file(job_dir, "reviews/gate_01/index.html")
    validation_started = time.monotonic()
    validate_review_page(review)
    validation_seconds = time.monotonic() - validation_started
    return {
        **result,
        "performance_mode": "warm_resume",
        "resume_seconds": round(resume_seconds, 3),
        "static_validation_seconds": round(validation_seconds, 3),
        "delivery_status": "browser_check_required",
        "preview_cache_version": PREVIEW_CACHE_VERSION,
        "code_root": str(code_root),
        "review_path": str(review),
    }


def review_server(job_dir: Path, *, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    """Return a loopback-only, read-only server for Job review files."""
    if host != "127.0.0.1":
        raise ValueError("review server host must be 127.0.0.1")
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise ValueError("review server port must be in 0..65535")
    job_dir = Path(job_dir)
    if job_dir.is_symlink():
        raise ValueError("job directory must not be a symlink")
    job_dir = job_dir.resolve()
    _job(job_dir)

    class ReviewHandler(BaseHTTPRequestHandler):
        def _target(self):
            relative = unquote(urlsplit(self.path).path).lstrip("/")
            if not relative.startswith("reviews/"):
                raise ValueError("review path is outside reviews")
            return _regular_file(_job_file(job_dir, relative), "review asset")

        def _serve(self, body: bool):
            try:
                target = self._target()
            except (OSError, ValueError):
                self.send_error(404)
                return
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if body:
                self.wfile.write(data)

        def do_GET(self):
            self._serve(True)

        def do_HEAD(self):
            self._serve(False)

        def _reject_write(self):
            self.send_error(405)

        do_POST = do_PUT = do_PATCH = do_DELETE = _reject_write

        def log_message(self, *_):
            pass

    return ThreadingHTTPServer((host, port), ReviewHandler)


def default_stage_runners(computer_use=None, preview_workers: int = 4) -> dict:
    """Return only the production stage runners implemented by the current Wave."""
    from .audio import run_audio_stage
    from .materials import run_research_stage
    from .proposal import run_proposal_stage
    from .remixer import run_edit_stage
    from .scene_plan import run_scene_plan_stage
    from .scripts import run_script_stage
    from .compose import run_compose_stage
    from .editor_handoff import run_capcut_stage
    return {
        "01_research": lambda job_dir: run_research_stage(
            job_dir, workers=preview_workers,
        ),
        "02_proposal": run_proposal_stage,
        "03_script": run_script_stage,
        "04_scene_plan": run_scene_plan_stage,
        "05_assets_audio": run_audio_stage,
        "06_edit": run_edit_stage,
        "07_compose": run_compose_stage,
        "08_capcut_final": (lambda job_dir: run_capcut_stage(job_dir, computer_use)),
    }


def approve(
    job_dir: Path,
    gate_id: str,
    decision: str,
    comment: str,
    decided_by_type: str = "human",
    decided_by_name: str = "operator",
) -> dict:
    job_dir = Path(job_dir)
    job = _job(job_dir)
    candidates = [stage_id for stage_id, _, gate in STAGES if gate == gate_id]
    if not candidates:
        raise ValueError("unknown gate")
    with _write_lock(job_dir, "approve", job):
        if gate_id == "gate_01" and decision == "approved" and _job_file(job_dir, "artifacts/01_research/shot_manifest.json").is_file():
            try:
                from .framework import validate_skill1_handoff
                validate_skill1_handoff(job_dir, job)
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise ValueError("formal Skill 1 handoff required before Gate 1 approval") from error
        awaiting = [stage for stage in candidates if (_checkpoint(job_dir, stage) or {}).get("status") == "awaiting_approval"]
        if not awaiting:
            raise ValueError("gate is not awaiting approval")
        stage_id = next((stage for stage in awaiting if _waiting_gate(job_dir, job, stage, _checkpoint(job_dir, stage))), None)
        if stage_id is None:
            raise ValueError("gate verification is not current")
        checkpoint = _checkpoint(job_dir, stage_id)
        if _valid_approval(job_dir, stage_id, job):
            raise ValueError("gate already approved")
        refs = []
        for bound_stage in _gate_bindings(stage_id):
            bound = _checkpoint(job_dir, bound_stage)
            refs.append({"checkpoint_id": bound["checkpoint_id"], "revision": bound["revision"], "sha256": _checkpoint_sha256(job_dir, bound_stage)})
        review_path = f"reviews/{gate_id}/index.html"
        review = job_dir / review_path
        previous = None
        try:
            previous = _checked_approval(job_dir, job, gate_id)
        except FileNotFoundError:
            pass
        constraints = []
        handoff_path = job_dir / "artifacts" / "08_capcut" / "handoff.json"
        native_handoff_current = any(
            isinstance(item, dict) and item.get("path") == "artifacts/08_capcut/handoff.json"
            for item in checkpoint.get("outputs", [])
        )
        if gate_id == "gate_06" and native_handoff_current and handoff_path.is_file():
            from .capcut_adapter import capcut_transition_scope
            handoff = json.loads(handoff_path.read_text(encoding="utf-8"))
            constraints = capcut_transition_scope(handoff)["scope_constraints"]
        payload = {
            "schema_version": "1.0.0", "approval_id": f"approval_{gate_id}", "job_id": job["job_id"],
            "gate_id": gate_id, "revision": 1 if previous is None else previous["revision"] + 1,
            "decision": decision, "decided_by": {"type": decided_by_type, "name": decided_by_name}, "decided_at": _now(),
            "review_path": review_path, "review_sha256": _sha256(review), "checkpoint_refs": refs,
            "constraints": constraints, "comment": comment,
        }
        write_approval(job_dir, payload)
        decision_log = job_dir / "state/decision_log.json"
        try:
            decisions = json.loads(decision_log.read_text(encoding="utf-8"))
        except FileNotFoundError:
            decisions = []
        if not isinstance(decisions, list):
            raise ValueError("invalid decision log")
        decisions.append({
            "gate_id": gate_id,
            "revision": payload["revision"],
            "decision": decision,
            "decided_by": payload["decided_by"],
            "decided_at": payload["decided_at"],
            "comment": comment,
        })
        atomic_write_json(decision_log, decisions)
        return {"status": decision, "stage_id": stage_id, "gate_id": gate_id, "revision": payload["revision"]}


def status(job_dir: Path) -> dict:
    job_dir = Path(job_dir)
    if _job_format(job_dir) == "legacy":
        return _legacy_inspect(job_dir)
    job = _job(job_dir)
    try:
        conflict = _downstream_conflict(job_dir, job)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        return {"status": "blocked", "stage_id": "unavailable", "gate_id": None,
                "reason": str(error), "next_command": None}
    if conflict:
        return {"status": "blocked", "stage_id": conflict[0], "gate_id": _gate_for(conflict[0]),
                "reason": f"downstream state conflict: {conflict[0]} advanced before {conflict[1]} was approved and current",
                "next_command": None}
    for stage_id, _, _ in STAGES:
        try:
            checkpoint = _checkpoint(job_dir, stage_id)
            _require_current_state(job_dir, job, stage_id, checkpoint)
            if checkpoint is None or checkpoint.get("status") == "pending":
                return {"status": "pending", "stage_id": stage_id, "gate_id": _gate_for(stage_id), "next_command": "workflow resume"}
            if checkpoint.get("status") == "running":
                return {"status": "running", "stage_id": stage_id, "gate_id": _gate_for(stage_id), "next_command": "workflow resume"}
            if checkpoint.get("status") == "failed":
                return {"status": "failed", "stage_id": stage_id, "gate_id": _gate_for(stage_id), "error_ref": checkpoint.get("error_ref"), "next_command": "workflow resume"}
            if checkpoint.get("status") == "stale":
                return {"status": "stale", "stage_id": stage_id, "gate_id": _gate_for(stage_id), "next_command": "workflow resume"}
            if (stage_id == "08_capcut_final" and checkpoint.get("status") == "awaiting_approval"
                    and not _gate_six_checkpoint_ready(job_dir, checkpoint)):
                return {"status": "blocked", "stage_id": stage_id, "gate_id": _gate_for(stage_id),
                        "reason": "deterministic CapCut draft hashes are not current", "next_command": "workflow resume"}
            if _waiting_gate(job_dir, job, stage_id, checkpoint):
                return {"status": "awaiting_approval", "stage_id": stage_id, "gate_id": _gate_for(stage_id), "next_command": "workflow approve"}
            if not _valid_cache(job_dir, job, stage_id, checkpoint):
                return {"status": "stale", "stage_id": stage_id, "gate_id": _gate_for(stage_id), "next_command": "workflow resume"}
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
            return {"status": "blocked", "stage_id": stage_id, "gate_id": _gate_for(stage_id), "reason": str(error), "next_command": None}
    return {"status": "workflow_completed", "stage_id": None, "gate_id": None, "next_command": None}


def inspect(job_dir: Path) -> dict:
    """Report one Job's current workflow position without changing its state."""
    job_dir = Path(job_dir)
    if _job_format(job_dir) == "legacy":
        return _legacy_inspect(job_dir)
    current = status(job_dir)
    stage_id = current.get("stage_id")
    gate_id = current.get("gate_id")
    evidence = []
    checkpoint = None
    if isinstance(stage_id, str):
        path = checkpoint_path(job_dir, stage_id)
        if path.is_file():
            evidence.append(f"state/checkpoints/{stage_id}.json")
        try:
            checkpoint = _checkpoint(job_dir, stage_id)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            pass
    if isinstance(gate_id, str) and (job_dir / "reviews" / gate_id / "index.html").is_file():
        evidence.append(f"reviews/{gate_id}/index.html")
    error_id = current.get("error_ref")
    if isinstance(error_id, str) and (job_dir / "state" / "errors" / f"{error_id}.json").is_file():
        evidence.append(f"state/errors/{error_id}.json")
    job = _job(job_dir)
    return {
        "format": "v2",
        "job_id": job["job_id"],
        "status": current["status"],
        "current_stage": stage_id or "unavailable",
        "checkpoint": stage_id if checkpoint is not None else "unavailable",
        "approval": gate_id or "unavailable",
        "blocker": current.get("reason") or current.get("error_ref") or "unavailable",
        "evidence_paths": evidence,
        "next_command": current.get("next_command"),
    }
