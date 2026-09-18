"""Repeatable code-test commands with auditable, job-safe reports."""

from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path

from .framework import load_job, load_research_inputs, utc_now
from .io import atomic_write_json, atomic_write_text


_KNOWN_FAILURES = {
    "test_resume_retries_only_failed_version_then_is_idempotent": {
        "group": "remixer_fixture_fingerprint",
        "reason": "legacy remixer test fixture uses a stale source fingerprint",
    },
}


def test_command(level: str) -> list[str]:
    commands = {
        "smoke": [
            sys.executable, "-m", "unittest", "tests.test_framework",
            "tests.test_state", "tests.test_assets", "tests.test_proposal",
        ],
        "focused": [
            sys.executable, "-m", "unittest", "tests.test_materials",
            "tests.test_scripts", "tests.test_audio", "tests.test_workflow",
            "tests.test_review", "tests.test_capcut_adapter", "tests.test_capcut_ui",
            "tests.test_compose",
        ],
        "full": [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
    }
    try:
        return commands[level]
    except KeyError as error:
        raise ValueError("level must be smoke, focused, or full") from error


def _test_count(output: str) -> int | None:
    match = re.search(r"Ran (\d+) tests?", output)
    return int(match.group(1)) if match else None


def _known_failures(output: str) -> list[dict]:
    return [
        {"test_id": test_id, **details}
        for test_id, details in _KNOWN_FAILURES.items()
        if test_id in output
    ]


def _source_integrity(job_dir: Path | None) -> dict:
    if job_dir is None:
        return {"status": "not_requested"}
    try:
        inputs = load_research_inputs(job_dir, load_job(job_dir))
    except (OSError, ValueError) as error:
        return {"status": "failed", "error": str(error)}
    return {
        "status": "passed",
        "source_count": len(inputs["manifest.json"]["sources"]),
        "reference_count": len(inputs["references.json"]["references"]),
    }


def _summary(report: dict) -> str:
    lines = [
        "# Unified Test Report",
        "",
        f"- level: {report['level']}",
        f"- code_tests: {report['code_tests']['status']}",
        f"- release_status: {report['release_status']}",
        f"- source_integrity: {report['source_integrity']['status']}",
        f"- capcut_structure: {report['capcut_structure']['status']}",
        f"- content_acceptance: {report['content_acceptance']['status']}",
    ]
    if report["known_failures"]:
        lines.append("- known_failures: " + ", ".join(item["test_id"] for item in report["known_failures"]))
    return "\n".join(lines) + "\n"


def run_test_command(level: str, command: list[str], report_path: Path, *, job_dir: Path | None = None) -> dict:
    """Run one test command and preserve all evidence before returning its status."""
    started_at = utc_now()
    started = time.monotonic()
    try:
        result = subprocess.run(command, check=False, capture_output=True, text=True)
        exit_code, stdout, stderr = result.returncode, result.stdout, result.stderr
    except OSError as error:
        exit_code, stdout, stderr = 127, "", str(error)
    duration_seconds = round(time.monotonic() - started, 3)
    output = stdout + "\n" + stderr
    known_failures = _known_failures(output)
    code_status = "passed" if exit_code == 0 else "failed"
    status = "passed" if exit_code == 0 else "blocked_known_failure" if known_failures else "failed"
    source_integrity = _source_integrity(job_dir)
    report = {
        "schema_version": "1.0.0",
        "started_at": started_at,
        "level": level,
        "status": status,
        "task_status": "code_tests_passed" if exit_code == 0 else "not_passed",
        "release_status": "not_ready",
        "code_tests": {
            "status": code_status,
            "command": command,
            "exit_code": exit_code,
            "duration_seconds": duration_seconds,
            "test_count": _test_count(output),
            "stdout": stdout,
            "stderr": stderr,
        },
        "real_media": {"status": "unverified", "reason": "not_run_by_code_test_level"},
        "source_integrity": source_integrity,
        "capcut_structure": {"status": "unverified", "reason": "requires_gate_06_evidence"},
        "content_acceptance": {"status": "unverified", "reason": "requires_human_gate"},
        "known_failures": known_failures,
    }
    atomic_write_json(Path(report_path), report)
    atomic_write_text(Path(report_path).with_suffix(".md"), _summary(report))
    return report


def run_test_level(level: str, report_path: Path, *, job_dir: Path | None = None) -> dict:
    return run_test_command(level, test_command(level), report_path, job_dir=job_dir)
