"""Atomic, job-local storage for workflow state."""

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from .io import atomic_write_json, atomic_write_text


SAFE_ID = re.compile(r"^[A-Za-z0-9_-]+$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
FINGERPRINT = re.compile(r"^sha256:[0-9a-f]{64}$")
CHECKPOINT_STATUSES = {"pending", "running", "completed", "awaiting_approval", "approved", "stale", "failed"}
COMPLETED_STATUSES = {"completed", "awaiting_approval", "approved"}
APPROVAL_DECISIONS = {"approved", "rejected", "changes_requested"}
SIMULATED_APPROVAL_TYPE = "simulated_test_controller"
SIMULATED_APPROVAL_NAME = "codex_e2e_test"
SIMULATED_APPROVAL_COMMENT = "NON_PRODUCTION_SIMULATION"


def require_safe_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        raise ValueError(f"invalid {label}")
    return value


def _job_path(job_dir: Path, *parts: str) -> Path:
    root = Path(job_dir).resolve()
    path = root.joinpath(*parts).resolve()
    if os.path.commonpath((str(root), str(path))) != str(root):
        raise ValueError("path escapes job directory")
    return path


def _read_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as stream:
        payload = json.load(stream)
    if not isinstance(payload, dict):
        raise ValueError(f"invalid JSON object: {path}")
    return payload


def require_approval_actor(job_dir: Path, decided_by: object, comment: object) -> dict:
    if (
        not isinstance(decided_by, dict)
        or set(decided_by) != {"type", "name"}
        or not isinstance(decided_by.get("name"), str)
        or not decided_by["name"]
    ):
        raise ValueError("invalid decided_by")
    if decided_by["type"] == "human":
        return decided_by
    if (
        decided_by["type"] != SIMULATED_APPROVAL_TYPE
        or decided_by["name"] != SIMULATED_APPROVAL_NAME
        or comment != SIMULATED_APPROVAL_COMMENT
    ):
        raise ValueError("invalid decided_by")
    job = _read_json(_job_path(job_dir, "job.json"))
    if job.get("test_mode") is not True:
        raise ValueError("simulated approval requires test_mode=true")
    return decided_by


def checkpoint_path(job_dir: Path, stage_id: str) -> Path:
    return _job_path(job_dir, "state", "checkpoints", f"{require_safe_id(stage_id, 'stage_id')}.json")


def _approval_path(job_dir: Path, gate_id: str) -> Path:
    return _job_path(job_dir, "state", "approvals", f"{require_safe_id(gate_id, 'gate_id')}.json")


def _require_revision(payload: dict) -> int:
    revision = payload.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        raise ValueError("invalid revision")
    return revision


def _require_keys(payload: dict, keys: tuple, label: str) -> None:
    for key in keys:
        if key not in payload:
            raise ValueError(f"missing {label} {key}")


def _require_sha256(value: object, label: str, *, fingerprint: bool = False) -> str:
    pattern = FINGERPRINT if fingerprint else SHA256
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"invalid {label}")
    return value


def _require_relative_path(job_dir: Path, value: object, label: str) -> Path:
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise ValueError(f"invalid {label}")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"invalid {label}")
    return _job_path(job_dir, *parts)


def _require_checkpoint_payload(job_dir: Path, payload: dict) -> tuple:
    _require_keys(payload, ("schema_version", "checkpoint_id", "job_id", "stage_id", "revision", "status", "started_at", "finished_at", "input_fingerprint", "inputs", "outputs", "validation", "error_ref"), "checkpoint")
    require_safe_id(payload["checkpoint_id"], "checkpoint_id")
    require_safe_id(payload["job_id"], "job_id")
    stage_id = require_safe_id(payload["stage_id"], "stage_id")
    revision = _require_revision(payload)
    if not isinstance(payload["status"], str) or payload["status"] not in CHECKPOINT_STATUSES:
        raise ValueError("invalid status")
    _require_sha256(payload["input_fingerprint"], "input_fingerprint", fingerprint=True)
    if not isinstance(payload["inputs"], list):
        raise ValueError("invalid inputs")
    for item in payload["inputs"]:
        if not isinstance(item, dict):
            raise ValueError("invalid inputs")
        require_safe_id(item.get("artifact_id"), "artifact_id")
        _require_revision(item)
        _require_sha256(item.get("sha256"), "sha256")
    if not isinstance(payload["outputs"], list):
        raise ValueError("invalid outputs")
    for item in payload["outputs"]:
        if not isinstance(item, dict):
            raise ValueError("invalid outputs")
        require_safe_id(item.get("artifact_id"), "artifact_id")
        _require_revision(item)
        _require_relative_path(job_dir, item.get("path"), "output path")
        _require_sha256(item.get("sha256"), "sha256")
    validation = payload["validation"]
    if not isinstance(validation, dict) or not isinstance(validation.get("status"), str):
        raise ValueError("invalid validation")
    _require_relative_path(job_dir, validation.get("report_path"), "report_path")
    _require_sha256(validation.get("report_sha256"), "validation report hash")
    if payload["error_ref"] is not None:
        require_safe_id(payload["error_ref"], "error_ref")
    return stage_id, revision


def _require_approval_payload(job_dir: Path, payload: dict) -> tuple:
    keys = ("schema_version", "approval_id", "job_id", "gate_id", "revision", "decision", "decided_by", "decided_at", "review_path", "review_sha256", "checkpoint_refs", "constraints", "comment")
    _require_keys(payload, keys, "approval")
    if set(payload) != set(keys):
        raise ValueError("invalid approval")
    if payload["schema_version"] != "1.0.0":
        raise ValueError("invalid schema_version")
    require_safe_id(payload["approval_id"], "approval_id")
    require_safe_id(payload["job_id"], "job_id")
    gate_id = require_safe_id(payload["gate_id"], "gate_id")
    revision = _require_revision(payload)
    if not isinstance(payload["decision"], str) or payload["decision"] not in APPROVAL_DECISIONS:
        raise ValueError("invalid decision")
    if not isinstance(payload["comment"], str):
        raise ValueError("invalid approval")
    require_approval_actor(job_dir, payload["decided_by"], payload["comment"])
    decided_at = payload["decided_at"]
    if not isinstance(decided_at, str):
        raise ValueError("invalid decided_at")
    try:
        timestamp = datetime.fromisoformat(decided_at[:-1] + "+00:00" if decided_at.endswith("Z") else decided_at)
    except ValueError as error:
        raise ValueError("invalid decided_at") from error
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("invalid decided_at")
    _require_relative_path(job_dir, payload["review_path"], "review_path")
    _require_sha256(payload["review_sha256"], "review hash")
    references = payload["checkpoint_refs"]
    if not isinstance(references, list) or not references:
        raise ValueError("invalid checkpoint_refs")
    for reference in references:
        if not isinstance(reference, dict) or set(reference) != {"checkpoint_id", "revision", "sha256"}:
            raise ValueError("invalid checkpoint_refs")
        require_safe_id(reference.get("checkpoint_id"), "checkpoint_id")
        _require_revision(reference)
        _require_sha256(reference.get("sha256"), "sha256")
    if not isinstance(payload["constraints"], list) or not all(isinstance(item, str) for item in payload["constraints"]):
        raise ValueError("invalid constraints")
    return gate_id, revision


def _require_next_revision(current: Path, revision: int) -> None:
    if current.is_file() and revision <= _require_revision(_read_json(current)):
        raise ValueError("revision must increase")


def archive_current(job_dir: Path, current: Path, category: str) -> Optional[Path]:
    category = require_safe_id(category, "category")
    root = Path(job_dir).resolve()
    current = Path(current).resolve()
    if os.path.commonpath((str(root), str(current))) != str(root):
        raise ValueError("path escapes job directory")
    if not current.is_file():
        return None
    payload = _read_json(current)
    revision = _require_revision(payload)
    archive = _job_path(job_dir, "state", "history", category, f"{current.stem}.r{revision}.json")
    if archive.exists():
        if _read_json(archive) == payload:
            return archive
        raise FileExistsError(archive)
    archive.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(archive, payload)
    return archive


def read_checkpoint(job_dir: Path, stage_id: str) -> dict:
    return _read_json(checkpoint_path(job_dir, stage_id))


def write_checkpoint(job_dir: Path, payload: dict) -> Path:
    if not isinstance(payload, dict):
        raise ValueError("checkpoint must be an object")
    stage_id, revision = _require_checkpoint_payload(job_dir, payload)
    current = checkpoint_path(job_dir, stage_id)
    _require_next_revision(current, revision)
    json.dumps(payload)
    archive_current(job_dir, current, "checkpoints")
    atomic_write_json(current, payload)
    append_event(job_dir, {"event": "checkpoint_written", "stage_id": stage_id, "revision": revision})
    return current


def read_approval(job_dir: Path, gate_id: str) -> dict:
    return _read_json(_approval_path(job_dir, gate_id))


def write_approval(job_dir: Path, payload: dict) -> Path:
    if not isinstance(payload, dict):
        raise ValueError("approval must be an object")
    gate_id, revision = _require_approval_payload(job_dir, payload)
    current = _approval_path(job_dir, gate_id)
    _require_next_revision(current, revision)
    json.dumps(payload)
    archive_current(job_dir, current, "approvals")
    atomic_write_json(current, payload)
    append_event(job_dir, {"event": "approval_written", "gate_id": gate_id, "revision": revision})
    return current


def append_event(job_dir: Path, payload: dict) -> Path:
    if not isinstance(payload, dict):
        raise ValueError("event must be an object")
    path = _job_path(job_dir, "state", "events.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    with path.open("a", encoding="utf-8") as stream:
        stream.write(line)
        stream.flush()
        os.fsync(stream.fileno())
    return path


def record_error(job_dir: Path, payload: dict, *, stdout: str = "", stderr: str = "") -> Path:
    if not isinstance(payload, dict):
        raise ValueError("error must be an object")
    _require_keys(payload, ("schema_version", "error_id", "job_id", "stage_id", "occurred_at", "command", "exit_code", "stdout_path", "stderr_path", "screenshot_paths", "diagnosis", "retry_of"), "error")
    error_id = require_safe_id(payload["error_id"], "error_id")
    require_safe_id(payload["job_id"], "job_id")
    require_safe_id(payload["stage_id"], "stage_id")
    if not isinstance(payload["command"], list) or not all(isinstance(part, str) for part in payload["command"]):
        raise ValueError("invalid command")
    if not isinstance(payload["exit_code"], int) or isinstance(payload["exit_code"], bool):
        raise ValueError("invalid exit_code")
    if not isinstance(stdout, str) or not isinstance(stderr, str):
        raise ValueError("stdout and stderr must be strings")
    path = _job_path(job_dir, "state", "errors", f"{error_id}.json")
    stdout_path = _require_relative_path(job_dir, payload["stdout_path"], "stdout_path")
    stderr_path = _require_relative_path(job_dir, payload["stderr_path"], "stderr_path")
    expected_stdout = _job_path(job_dir, "state", "errors", f"{error_id}.stdout.log")
    expected_stderr = _job_path(job_dir, "state", "errors", f"{error_id}.stderr.log")
    if stdout_path != expected_stdout or stderr_path != expected_stderr:
        raise ValueError("invalid stdout_path or stderr_path")
    if not isinstance(payload["screenshot_paths"], list):
        raise ValueError("invalid screenshot_paths")
    for screenshot in payload["screenshot_paths"]:
        _require_relative_path(job_dir, screenshot, "screenshot_paths")
    if payload["retry_of"] is not None:
        require_safe_id(payload["retry_of"], "retry_of")
    if any(os.path.lexists(candidate) for candidate in (path, stdout_path, stderr_path)):
        raise FileExistsError(error_id)
    json.dumps(payload)
    atomic_write_text(stdout_path, stdout)
    atomic_write_text(stderr_path, stderr)
    atomic_write_json(path, payload)
    append_event(job_dir, {"event": "error_recorded", "error_id": error_id})
    return path


def mark_stale(job_dir: Path, stage_id: str) -> Path:
    payload = read_checkpoint(job_dir, stage_id)
    if payload.get("status") not in COMPLETED_STATUSES:
        raise ValueError("only completed checkpoints can become stale")
    payload["revision"] = _require_revision(payload) + 1
    payload["status"] = "stale"
    return write_checkpoint(job_dir, payload)
