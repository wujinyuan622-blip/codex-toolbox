"""Fail-closed CapCut UI verification state machine."""

import copy
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from urllib.parse import unquote, urlparse

from .capcut_adapter import (
    CORE_LOGICAL_TRACKS,
    TRANSITION_NATIVE_STATUS,
    TRANSITION_SCOPE_CONSTRAINTS,
    capcut_template_sha256,
)


_ID = re.compile(r"[A-Za-z0-9_.:-]{8,128}")
_TOOL_IDENTITY = "computer-use-client.mjs@1.0.1000550"
_APP_ID = "com.lemon.lvoverseas"
_WORKER_ACTIONS = frozenset({
    "preflight", "execution_context", "driver_preflight", "open_draft", "read_tracks",
    "set_track_enabled", "save", "close", "reopen", "screenshot", "finish",
})


def capcut_gui_error_code(error: Exception) -> str:
    """Map host failures to the small Gate 6 diagnostic vocabulary."""
    raw = str(error) or error.__class__.__name__
    if any(token in raw for token in ("windowNotFoundAtPosition", "noWindowsAvailable", "cgWindowNotFound")):
        return "window_not_found"
    if any(token in raw for token in ("coordinate_window", "window_channel", "worker_timeout", "timeoutReached", "calibration_missing", "calibration_invalid", "native_track_state_unavailable", "target_hit_unverified")):
        return "coordinate_channel_unavailable"
    if any(token in raw for token in ("media_binding", "draft_media_binding", "draft_changed")):
        return "draft_media_binding"
    if any(token in raw for token in ("readback_mismatch", "focus_changed", "state_drift")):
        return "state_drift"
    return "unknown"


def classify_capcut_gui_error(error: Exception) -> dict:
    """Keep the host error verbatim while separating retryable channel failures."""
    raw = str(error) or error.__class__.__name__
    unavailable = (
        "computer_use_worker_timeout", "computer_use_window_channel_unavailable",
        "capcut_coordinate_window_unavailable", "timeoutReached", "capcut_calibration_missing",
        "capcut_calibration_invalid", "capcut_native_track_state_unavailable", "capcut_target_hit_unverified",
        "noWindowsAvailable", "cgWindowNotFound",
    )
    deferred = any(token in raw for token in unavailable)
    return {
        "status": "deferred" if deferred else "blocked",
        "reason": "computer_use_window_channel_unavailable" if deferred else "capcut_gui_sample_blocked",
        "error": raw,
    }


class FileComputerUseHost:
    """Synchronous bridge to an official Computer Use worker in another runtime."""

    provider = "openai_computer_use"
    tool_identity = _TOOL_IDENTITY

    def __init__(self, exchange_dir: Path, *, timeout: float = 300):
        self.exchange_dir = Path(exchange_dir).resolve()
        self.exchange_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = float(timeout)
        self.profile = None

    def _request(self, action: str, payload: dict) -> object:
        if action not in _WORKER_ACTIONS:
            raise ValueError(f"unsupported Computer Use action: {action}")
        if not isinstance(payload, dict):
            raise ValueError("Computer Use action payload must be an object")
        request_id = f"request_{uuid.uuid4().hex}"
        request = {"request_id": request_id, "action": action, "payload": payload}
        request_path = self.exchange_dir / "request.json"
        response_path = self.exchange_dir / "response.json"
        temporary = self.exchange_dir / "request.tmp"
        response_path.unlink(missing_ok=True)
        temporary.write_text(json.dumps(request), encoding="utf-8")
        os.replace(temporary, request_path)
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            try:
                response = json.loads(response_path.read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError):
                time.sleep(0.05)
                continue
            if response.get("request_id") != request_id:
                time.sleep(0.05)
                continue
            if response.get("action") not in {None, action}:
                raise RuntimeError("computer_use_worker_action_mismatch")
            request_path.unlink(missing_ok=True)
            response_path.unlink(missing_ok=True)
            if response.get("status") != "ok":
                raw_error = response.get("raw_error") or response.get("error") or "computer_use_worker_failed"
                error_code = response.get("error_code") or capcut_gui_error_code(RuntimeError(raw_error))
                raise RuntimeError(f"{error_code}:{raw_error}")
            return response.get("result")
        raise TimeoutError(f"computer_use_worker_timeout:{action}")

    def preflight(self, profile: dict) -> dict:
        self.profile = profile
        result = self._request("preflight", {"profile": profile})
        if not isinstance(result, dict):
            raise RuntimeError("invalid_computer_use_preflight")
        return result

    def driver_for(self, variant_id: str, staged_path: Path, job_root: Path, *, gui_path: Path = None):
        return _FileComputerUseDriver(self, variant_id, staged_path, job_root, gui_path)


def write_capcut_gui_calibration(job_root: Path, profile: dict, preflight: dict) -> Path:
    """Persist one observed calibration record before any track click."""
    from .io import atomic_write_json

    root = Path(job_root).resolve(strict=True)
    observed = preflight if isinstance(preflight, dict) else {}
    profile_calibration = profile.get("gui_calibration", {}) if isinstance(profile, dict) else {}
    observed_calibration = observed.get("calibration", {}) if isinstance(observed.get("calibration"), dict) else {}
    path = root / "artifacts" / "08_capcut" / "gui_calibration.json"
    existing = {}
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    track_controls = (
        observed_calibration.get("track_controls")
        or profile_calibration.get("track_controls", {})
        or existing.get("track_controls", {})
    )
    calibration = {
        "version": "1.0",
        "status": "calibrated" if track_controls else "observed_unverified",
        "app": copy.deepcopy(profile.get("app", {})) if isinstance(profile, dict) else {},
        "provider": "openai_computer_use",
        "tool_identity": _TOOL_IDENTITY,
        "observed": {
            "screen_unlocked": observed.get("screen_unlocked"),
            "focused_app": observed.get("focused_app"),
            "app_version": observed.get("app_version"),
            "unknown_dialog": observed.get("unknown_dialog"),
            "screenshot_dimensions": observed.get("screenshot_dimensions"),
            "display_scale": observed.get("display_scale"),
            "timeline_layout_sha256": observed.get("timeline_layout_sha256"),
        },
        "track_controls": copy.deepcopy(track_controls),
    }
    atomic_write_json(path, calibration)
    return path


class _FileComputerUseDriver:
    def __init__(self, host: FileComputerUseHost, variant_id: str, staged_path: Path, job_root: Path, gui_path: Path = None):
        self.host = host
        self.context = {
            "variant_id": variant_id,
            "staged_path": str(Path(staged_path).resolve()),
            "job_root": str(Path(job_root).resolve()),
        }
        if gui_path is not None:
            self.context["gui_path"] = str(Path(gui_path).resolve())
        self.gui_path = Path(gui_path).resolve() if gui_path is not None else None

    def _request(self, action: str, **payload):
        return self.host._request(action, {**self.context, **payload})

    def execution_context(self):
        return self._request("execution_context")

    def preflight(self, expected_version):
        return self._request("driver_preflight", expected_version=expected_version)

    def open_draft(self, draft_path):
        staged = Path(draft_path).resolve()
        drafts_root = (self.host.profile or {}).get("drafts_root")
        if self.gui_path is None and drafts_root:
            target = Path(drafts_root).resolve() / staged.name
            if target.exists() or target.is_symlink():
                raise RuntimeError("capcut_existing_gui_draft")
            shutil.copytree(staged, target)
            from .editor_handoff import _rebind_modern_capcut_metadata
            _rebind_modern_capcut_metadata(target)
            self.gui_path = target
            return self._request("open_draft", draft_path=str(target), gui_path=str(target))
        if self.gui_path is not None:
            return self._request("open_draft", draft_path=str(self.gui_path), gui_path=str(self.gui_path))
        return self._request("open_draft", draft_path=str(staged))

    def read_tracks(self):
        return self._request("read_tracks")

    def set_track_enabled(self, track, enabled):
        return self._request("set_track_enabled", track=track, enabled=bool(enabled))

    def save(self):
        return self._request("save")

    def close(self):
        return self._request("close")

    def reopen(self):
        return self._request("reopen")

    def screenshot(self, name):
        remote = self._request("screenshot", name=name)
        if not isinstance(remote, str) or not remote.startswith("file://") or not remote.lower().endswith((".jpeg", ".jpg")):
            return remote
        source = unquote(urlparse(remote).path)
        relative = Path("reviews") / "gate_06" / "screenshots" / f"{name}.png"
        output = Path(self.context["job_root"]) / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["/usr/bin/sips", "-s", "format", "png", source, "--out", str(output)], check=True, capture_output=True)
        return relative.as_posix()

    def finish(self):
        result = self._request("finish")
        return result


class HostReportedGuiEvidence:
    """Structured host report; it is not signed and requires human Gate 6."""

    __slots__ = ("_payload",)

    def __init__(self, payload):
        self._payload = copy.deepcopy(payload)

    @property
    def payload(self):
        return copy.deepcopy(self._payload)

    def with_published_sha256(self, value: str):
        if re.fullmatch(r"[0-9a-f]{64}", value or "") is None:
            raise ValueError("invalid published CapCut draft hash")
        payload = self.payload
        payload["draft"]["published_sha256"] = value
        return HostReportedGuiEvidence(payload)


@contextmanager
def capcut_operation_lock(lock_path: Path):
    """Hold one non-blocking lock across compile, GUI checks, and publish."""
    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("capcut_concurrent_operation") from error
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def _independent(bindings: dict) -> None:
    if set(bindings) != set(CORE_LOGICAL_TRACKS):
        raise ValueError("all six logical tracks are required")
    caption = set(bindings.get("caption_motion", []))
    packaging = set(bindings.get("dynamic_packaging", []))
    if not caption or not packaging or caption & packaging:
        raise ValueError("caption and packaging elements must be independent")
    if not bindings.get("sfx"):
        raise ValueError("native sfx track is required")


def _relative_file(root: Path, value: str, label: str) -> tuple[str, str]:
    if not isinstance(value, str) or not value:
        raise ValueError(f"invalid {label}")
    try:
        path = (root / value).resolve(strict=True)
        relative = path.relative_to(root)
    except (OSError, ValueError) as error:
        raise ValueError(f"{label} must be job-contained") from error
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"invalid {label}")
    return relative.as_posix(), hashlib.sha256(path.read_bytes()).hexdigest()


def _guard(driver, expected_version: str, draft_id: str, expected_draft) -> None:
    state = driver.preflight(expected_version)
    if not isinstance(state, dict) or state.get("screen_unlocked") is not True:
        raise RuntimeError("screen_locked")
    if state.get("app_version") != expected_version:
        raise RuntimeError("capcut_version_changed")
    if state.get("unknown_dialog") is not None:
        raise RuntimeError("unknown_dialog")
    if state.get("focused_app") != _APP_ID:
        raise RuntimeError("capcut_focus_changed")
    active = state.get("active_draft_id")
    if expected_draft is True and active != draft_id:
        raise RuntimeError("capcut_draft_focus_changed")
    if expected_draft is False and active not in {None, ""}:
        raise RuntimeError("capcut_draft_focus_changed")


def _snapshot_expected(initial: dict, hidden: str) -> dict:
    expected = copy.deepcopy(initial)
    expected[hidden] = []
    return expected


def verify_capcut_draft(
    draft_path: Path,
    expected_version: str,
    driver,
    lock_path: Path,
    expected_bindings: dict,
    evidence_context: dict,
    *,
    lock_held: bool = False,
) -> HostReportedGuiEvidence:
    """Create an unsigned host report after the guarded GUI state machine passes."""
    draft, lock_path = Path(draft_path).resolve(strict=True), Path(lock_path)
    if not draft.is_dir() or expected_version != "9.1.0":
        raise ValueError("invalid CapCut verification target")
    _independent(expected_bindings)
    root = Path(evidence_context.get("job_root", "")).resolve(strict=True)
    variant_id = evidence_context.get("variant_id")
    if not isinstance(variant_id, str) or not variant_id.startswith("version_"):
        raise ValueError("invalid CapCut evidence context")
    spec_path, current_spec_hash = _relative_file(root, evidence_context.get("spec_path"), "CapCut spec")
    if current_spec_hash != evidence_context.get("spec_sha256"):
        raise ValueError("CapCut spec hash changed")
    for name in ("runtime_sha256", "node_sha256", "template_sha256"):
        if not isinstance(evidence_context.get(name), str) or re.fullmatch(r"[0-9a-f]{64}", evidence_context[name]) is None:
            raise ValueError("invalid CapCut evidence context")
    if (
        evidence_context.get("transition_native_status") != TRANSITION_NATIVE_STATUS
        or evidence_context.get("scope_constraints") != TRANSITION_SCOPE_CONSTRAINTS
    ):
        raise ValueError("invalid CapCut transition scope context")
    if evidence_context.get("app_bundle_id") != _APP_ID:
        raise ValueError("invalid CapCut evidence context")
    published_path = evidence_context.get("published_path")
    if not isinstance(published_path, str) or not Path(published_path).is_absolute():
        raise ValueError("invalid CapCut evidence context")
    execution = driver.execution_context()
    if (
        not isinstance(execution, dict)
        or execution.get("provider") != "openai_computer_use"
        or execution.get("tool_identity") != _TOOL_IDENTITY
        or _ID.fullmatch(execution.get("run_id", "")) is None
        or _ID.fullmatch(execution.get("session_id", "")) is None
        or not isinstance(execution.get("observed_at"), str)
        or not execution["observed_at"].endswith("Z")
    ):
        raise ValueError("valid Computer Use host metadata required")

    steps, snapshots = [], {}
    descriptor = None
    try:
        if not lock_held:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError("capcut_concurrent_operation") from error

        draft_id = draft.name

        def step(name, action, before, after):
            _guard(driver, expected_version, draft_id, before)
            value = action()
            _guard(driver, expected_version, draft_id, after)
            steps.append({"name": name, "status": "passed"})
            return value

        step("open_draft", lambda: driver.open_draft(draft), False, True)
        initial = step("read_initial", driver.read_tracks, True, True)
        if initial != expected_bindings:
            raise RuntimeError("capcut_track_readback_mismatch")
        snapshots["initial"] = initial
        before_path = step("screenshot_before", lambda: driver.screenshot(f"before_{variant_id}"), True, True)

        step("caption_off", lambda: driver.set_track_enabled("caption_motion", False), True, True)
        snapshots["caption_off"] = step("read_caption_off", driver.read_tracks, True, True)
        if snapshots["caption_off"] != _snapshot_expected(initial, "caption_motion"):
            raise RuntimeError("capcut_toggle_readback_mismatch")
        step("caption_on", lambda: driver.set_track_enabled("caption_motion", True), True, True)
        snapshots["caption_restored"] = step("read_caption_restored", driver.read_tracks, True, True)
        if snapshots["caption_restored"] != initial:
            raise RuntimeError("capcut_toggle_readback_mismatch")

        step("packaging_off", lambda: driver.set_track_enabled("dynamic_packaging", False), True, True)
        snapshots["packaging_off"] = step("read_packaging_off", driver.read_tracks, True, True)
        if snapshots["packaging_off"] != _snapshot_expected(initial, "dynamic_packaging"):
            raise RuntimeError("capcut_toggle_readback_mismatch")
        step("packaging_on", lambda: driver.set_track_enabled("dynamic_packaging", True), True, True)
        snapshots["packaging_restored"] = step("read_packaging_restored", driver.read_tracks, True, True)
        if snapshots["packaging_restored"] != initial:
            raise RuntimeError("capcut_toggle_readback_mismatch")

        step("save", driver.save, True, True)
        step("close", driver.close, True, False)
        step("reopen", driver.reopen, False, True)
        snapshots["reopened"] = step("read_reopened", driver.read_tracks, True, True)
        if snapshots["reopened"] != initial:
            raise RuntimeError("capcut_reopen_readback_mismatch")
        after_path = step("screenshot_after", lambda: driver.screenshot(f"reopened_{variant_id}"), True, True)
        before_relative, before_sha = _relative_file(root, before_path, "CapCut before screenshot")
        after_relative, after_sha = _relative_file(root, after_path, "CapCut after screenshot")
        payload = {
            "version": "1.0", "trust_level": "host_reported_unverified",
            **execution, "variant_id": variant_id,
            "transition_native_status": TRANSITION_NATIVE_STATUS,
            "scope_constraints": list(TRANSITION_SCOPE_CONSTRAINTS),
            "app": {"bundle_id": _APP_ID, "version": expected_version},
            "draft": {
                "draft_id": draft_id, "observed_path": str(draft),
                "published_path": published_path,
                "observed_sha256": capcut_template_sha256(draft), "published_sha256": None,
            },
            "bindings": {
                "spec_path": spec_path, "spec_sha256": current_spec_hash,
                "runtime_sha256": evidence_context["runtime_sha256"],
                "node_sha256": evidence_context["node_sha256"],
                "template_sha256": evidence_context["template_sha256"],
            },
            "steps": steps, "snapshots": snapshots,
            "screenshots": {
                "before": {"path": before_relative, "sha256": before_sha},
                "after": {"path": after_relative, "sha256": after_sha},
            },
            "checks": ["six_core_tracks", "caption_toggle", "dynamic_packaging_toggle", "save_close_reopen"],
        }
        return HostReportedGuiEvidence(payload)
    finally:
        if descriptor is not None:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)
