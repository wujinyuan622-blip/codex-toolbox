import json
import platform
import re
import string
from pathlib import Path
from typing import Protocol, runtime_checkable

from tiktok_remix.editor_handoff import (
    _safe_component,
    _trusted_directory,
    _verified_package,
    _write_json,
)


STEPS = (
    "create_blank_draft",
    "import_media_srt",
    "assemble_order",
    "save",
    "reopen",
    "verify_tracks",
)

SELECTORS = {
    "new_button", "draft_name_input", "draft_identity",
    "import_media_button", "import_srt_button", "file_dialog",
    "file_name_input", "file_confirm", "imported_media_item", "imported_srt",
    "media_item", "save_marker", "back_to_projects", "projects_page",
    "draft_card", "video_track", "overlay_track", "voice_track",
    "music_track", "subtitle_track",
}
LOCATOR_KEYS = {"scope", "title", "title_re", "auto_id", "control_type", "found_index"}
SELECTOR_PLACEHOLDERS = {
    "draft_identity": {"draft_name"},
    "draft_card": {"draft_name"},
    "imported_media_item": {"media_name"},
    "media_item": {"media_name"},
    "imported_srt": {"srt_name"},
}
POSITION_TOLERANCE_MAX_US = 50_000


@runtime_checkable
class NativePackagingBackend(Protocol):
    """Native V2 operations; implementations must provide readback evidence."""

    def create_text(self, element: dict) -> None: ...
    def apply_caption_style(self, element: dict) -> None: ...
    def import_image(self, element: dict) -> None: ...
    def apply_keyframes(self, element: dict) -> None: ...
    def set_speed(self, element: dict) -> None: ...
    def apply_transition(self, element: dict) -> None: ...
    def apply_effect(self, element: dict) -> None: ...
    def apply_audio_fade(self, element: dict) -> None: ...
    def apply_mutation(self, mutation: dict) -> None: ...
    def read_packaging_properties(self) -> dict: ...
    def save(self) -> dict: ...
    def close_application(self) -> dict: ...
    def launch_application(self) -> dict: ...


def _values(probes):
    return {
        key: value() if callable(value) else value
        for key, value in probes.items()
    }


def _load_profile(profile_path: Path) -> dict:
    path = Path(profile_path) if profile_path is not None else None
    if path is None or path.is_symlink() or not path.is_file():
        raise ValueError("verified JianYing profile required")
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError("invalid JianYing profile") from error
    required = {
        "version", "process_name", "window_title_re", "window_rect",
        "display_scale", "draft_format", "timeline_origin_x",
        "pixels_per_second", "position_tolerance_us", "saved_text", "selectors",
    }
    if (
        not isinstance(profile, dict)
        or not required <= set(profile)
        or not isinstance(profile["version"], str)
        or not profile["version"]
        or not isinstance(profile["process_name"], str)
        or not profile["process_name"]
        or not isinstance(profile["window_title_re"], str)
        or not profile["window_title_re"]
        or not isinstance(profile["window_rect"], list)
        or len(profile["window_rect"]) != 4
        or not all(isinstance(value, int) for value in profile["window_rect"])
        or not isinstance(profile["display_scale"], (int, float))
        or profile["display_scale"] <= 0
        or profile["draft_format"] not in {"plaintext", "encrypted", "unknown"}
        or not isinstance(profile["timeline_origin_x"], int)
        or isinstance(profile["timeline_origin_x"], bool)
        or not (
            profile["window_rect"][0]
            <= profile["timeline_origin_x"]
            <= profile["window_rect"][2]
        )
        or not isinstance(profile["pixels_per_second"], (int, float))
        or isinstance(profile["pixels_per_second"], bool)
        or profile["pixels_per_second"] <= 0
        or not isinstance(profile["position_tolerance_us"], int)
        or isinstance(profile["position_tolerance_us"], bool)
        or profile["position_tolerance_us"] < 0
        or profile["position_tolerance_us"] > POSITION_TOLERANCE_MAX_US
        or not isinstance(profile["saved_text"], str)
        or not profile["saved_text"]
        or not isinstance(profile["selectors"], dict)
        or set(profile["selectors"]) != SELECTORS
        or any(
            not isinstance(locator, dict) or not locator
            or not set(locator) <= LOCATOR_KEYS
            or locator.get("scope", "main") not in {"main", "desktop"}
            or not any(key != "scope" for key in locator)
            or any(
                (
                    not isinstance(value, str)
                    or not value
                )
                if key in {"scope", "title", "title_re", "auto_id", "control_type"}
                else (
                    not isinstance(value, int)
                    or isinstance(value, bool)
                    or value < 0
                )
                for key, value in locator.items()
            )
            for locator in profile["selectors"].values()
        )
        or any(
            profile["selectors"][name].get("scope") != "desktop"
            for name in {"file_dialog", "file_name_input", "file_confirm"}
        )
        or any(
            profile["selectors"][name].get("scope", "main") != "main"
            for name in SELECTORS - {"file_dialog", "file_name_input", "file_confirm"}
        )
    ):
        raise ValueError("invalid JianYing profile")
    try:
        re.compile(profile["window_title_re"])
        for locator in profile["selectors"].values():
            if "title_re" in locator:
                re.compile(locator["title_re"])
    except re.error as error:
        raise ValueError("invalid JianYing profile") from error
    formatter = string.Formatter()
    for name, locator in profile["selectors"].items():
        placeholders = {
            field
            for value in locator.values()
            if isinstance(value, str)
            for _, field, _, _ in formatter.parse(value)
            if field
        }
        if not placeholders <= SELECTOR_PLACEHOLDERS.get(name, set()):
            raise ValueError("invalid JianYing profile")
    return profile


def _configure_windows_apis(user32, kernel32, version):
    import ctypes
    from ctypes import wintypes

    callback = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
        wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
    )
    user32.EnumWindows.argtypes = [callback, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    if hasattr(user32, "GetDpiForWindow"):
        user32.GetDpiForWindow.argtypes = [wintypes.HWND]
        user32.GetDpiForWindow.restype = wintypes.UINT
    user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.GetUserObjectInformationW.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetUserObjectInformationW.restype = wintypes.BOOL
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    user32.CloseDesktop.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    version.GetFileVersionInfoW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
    ]
    version.GetFileVersionInfoW.restype = wintypes.BOOL
    version.VerQueryValueW.argtypes = [
        wintypes.LPCVOID, wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.UINT),
    ]
    version.VerQueryValueW.restype = wintypes.BOOL
    return callback


def _file_version(path: str, version) -> str:
    import ctypes
    from ctypes import wintypes

    size = version.GetFileVersionInfoSizeW(path, None)
    if not size:
        return ""
    buffer = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(path, 0, size, buffer):
        return ""
    pointer, length = ctypes.c_void_p(), wintypes.UINT()
    if not version.VerQueryValueW(buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)):
        return ""

    class FixedInfo(ctypes.Structure):
        _fields_ = [
            ("signature", wintypes.DWORD), ("structure_version", wintypes.DWORD),
            ("file_version_ms", wintypes.DWORD), ("file_version_ls", wintypes.DWORD),
            ("product_version_ms", wintypes.DWORD), ("product_version_ls", wintypes.DWORD),
            ("file_flags_mask", wintypes.DWORD), ("file_flags", wintypes.DWORD),
            ("file_os", wintypes.DWORD), ("file_type", wintypes.DWORD),
            ("file_subtype", wintypes.DWORD), ("file_date_ms", wintypes.DWORD),
            ("file_date_ls", wintypes.DWORD),
        ]

    info = ctypes.cast(pointer, ctypes.POINTER(FixedInfo)).contents
    return f"{info.file_version_ms >> 16}.{info.file_version_ms & 0xffff}"


def _input_desktop_ready(user32, target_hwnd) -> bool:
    import ctypes
    from ctypes import wintypes

    desktop = user32.OpenInputDesktop(0, False, 0x0100)
    if not desktop:
        return False
    try:
        name = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD()
        named_default = (
            user32.GetUserObjectInformationW(
                desktop, 2, name, ctypes.sizeof(name), ctypes.byref(needed)
            )
            and name.value == "Default"
        )
        return bool(named_default and user32.GetForegroundWindow() == target_hwnd)
    finally:
        user32.CloseDesktop(desktop)


def _windows_snapshot(profile: dict) -> dict:
    import ctypes
    from ctypes import wintypes

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    version_api = ctypes.WinDLL("version", use_last_error=True)
    callback_type = _configure_windows_apis(user32, kernel32, version_api)
    matches = []

    @callback_type
    def visit(hwnd, _):
        length = user32.GetWindowTextLengthW(hwnd)
        if not length:
            return True
        title = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title, len(title))
        if re.fullmatch(profile["window_title_re"], title.value):
            matches.append(hwnd)
        return True

    user32.EnumWindows(visit, 0)
    if len(matches) != 1:
        return {}
    hwnd = matches[0]
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    process = kernel32.OpenProcess(0x1000, False, pid.value)
    executable = ""
    if process:
        try:
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
                executable = buffer.value
        finally:
            kernel32.CloseHandle(process)
    rect = wintypes.RECT()
    window_rect = (
        (rect.left, rect.top, rect.right, rect.bottom)
        if user32.GetWindowRect(hwnd, ctypes.byref(rect))
        else None
    )
    get_dpi = getattr(user32, "GetDpiForWindow", None)
    display_scale = round(get_dpi(hwnd) / 96, 4) if get_dpi else None
    input_unlocked = _input_desktop_ready(user32, hwnd)
    measured_version = _file_version(executable, version_api) if executable else ""
    return {
        "process_verified": (
            bool(executable)
            and Path(executable).name.casefold() == profile["process_name"].casefold()
        ),
        "version": measured_version,
        "input_unlocked": input_unlocked,
        "window_rect": window_rect,
        "display_scale": display_scale,
        "evidence_verified": bool(executable and measured_version and window_rect and display_scale),
    }


def _native_windows_probes(profile: dict) -> dict:
    return {
        "os_name": "Windows",
        "expected_version": profile["version"],
        "draft_format": profile["draft_format"],
        "expected_window_rect": tuple(profile["window_rect"]),
        "expected_display_scale": float(profile["display_scale"]),
        **_windows_snapshot(profile),
    }


def check_jianying_environment(probes=None, profile=None) -> dict:
    if probes is None and platform.system() == "Windows":
        probes = (
            _native_windows_probes(profile)
            if isinstance(profile, dict)
            else {"os_name": "Windows"}
        )
    values = _values(probes or {"os_name": platform.system()})
    required = (
        "os_name", "process_verified", "version", "expected_version",
        "draft_format", "input_unlocked", "window_rect",
        "expected_window_rect", "display_scale", "expected_display_scale",
        "evidence_verified",
    )
    draft_format = values.get("draft_format", "unknown")
    try:
        version = tuple(map(int, values.get("version", "").split(".")[:2]))
    except ValueError:
        version = ()
    strategy = "direct" if draft_format == "plaintext" and len(version) == 2 and version <= (5, 9) else "ui"
    errors = [f"missing_{key}" for key in required if key not in values]
    if values.get("os_name") != "Windows":
        errors.append("not_windows")
    if values.get("process_verified") is not True:
        errors.append("process_unverified")
    if not values.get("version") or values.get("version") != values.get("expected_version"):
        errors.append("wrong_version")
    if values.get("input_unlocked") is not True:
        errors.append("locked")
    if not values.get("window_rect") or values.get("window_rect") != values.get("expected_window_rect"):
        errors.append("wrong_rectangle")
    if values.get("display_scale") != values.get("expected_display_scale"):
        errors.append("wrong_scale")
    if values.get("evidence_verified") is not True:
        errors.append("unverified")
    return {
        "status": "ready" if not errors else "blocked",
        "strategy": strategy,
        "version": values.get("version"),
        "errors": errors,
    }


def _manifest_facts(manifest):
    segments = sorted(
        (
            segment["timeline_start_us"], track_index, segment_index,
            track["type"], segment,
        )
        for track_index, track in enumerate(manifest["tracks"])
        for segment_index, segment in enumerate(track["segments"])
    )
    tracks = {kind: [] for kind in ("video", "overlay", "voice", "music")}
    for start, track_index, segment_index, track_type, segment in segments:
        tracks[track_type].append({
            "media_name": Path(segment["path"]).name,
            "start_us": start,
            "duration_us": segment["duration_us"],
            "track_index": track_index,
            "segment_index": segment_index,
        })
    counts = {kind: len(items) for kind, items in tracks.items()}
    counts["subtitle"] = 1
    return {
        "segments": segments,
        "tracks": tracks,
        "counts": counts,
        "media": sorted({
            segment["path"]
            for track in manifest["tracks"]
            for segment in track["segments"]
        }),
    }


def _snapshot_matches_manifest(snapshot, facts, tolerance_us):
    for kind, expected in facts["tracks"].items():
        actual = snapshot.get("tracks", {}).get(kind)
        if not isinstance(actual, list) or len(actual) != len(expected):
            return False
        for observed, wanted in zip(actual, expected):
            if (
                observed.get("media_name") != wanted["media_name"]
                or observed.get("editable") is not True
                or abs(observed.get("start_us", -1) - wanted["start_us"])
                > tolerance_us
                or abs(observed.get("duration_us", -1) - wanted["duration_us"])
                > tolerance_us
            ):
                return False
    return (
        bool(snapshot.get("subtitle"))
        and all(item.get("editable") is True for item in snapshot["subtitle"])
    )


class _PywinautoBackend:
    def __init__(self, package_dir, profile, desktop, send_keys):
        self.package_dir = package_dir
        self.selectors = profile["selectors"]
        self.origin_x = profile["timeline_origin_x"]
        self.pixels_per_second = float(profile["pixels_per_second"])
        self.tolerance_us = profile["position_tolerance_us"]
        self.saved_text = profile["saved_text"]
        self.send_keys = send_keys
        self.desktop = desktop
        self.window = desktop.window(title_re=profile["window_title_re"])
        self.window.wait("exists enabled visible", timeout=15)

    def _control(self, name, **context):
        locator = {
            key: value.format(**context) if isinstance(value, str) else value
            for key, value in self.selectors[name].items()
            if key != "scope"
        }
        if self.selectors[name].get("scope", "main") == "desktop":
            if name == "file_dialog":
                return self.desktop.window(**locator)
            return self._control("file_dialog").child_window(**locator)
        return self.window.child_window(**locator)

    @staticmethod
    def _exists(control):
        control.wait("exists enabled visible", timeout=15)
        return control.exists(timeout=5)

    def run_step(self, step, manifest):
        return getattr(self, f"_{step}")(manifest)

    def _create_blank_draft(self, manifest):
        new_button = self._control("new_button")
        self._exists(new_button)
        new_button.click_input()
        name_input = self._control("draft_name_input")
        self._exists(name_input)
        name_input.set_edit_text(manifest["draft_name"])
        identity = self._control("draft_identity", draft_name=manifest["draft_name"])
        native_id = identity.window_text() if self._exists(identity) else ""
        return {
            "step": "create_blank_draft",
            "verified": native_id == manifest["draft_name"],
            "blank_draft_id": native_id,
        }

    def _import_media_srt(self, manifest):
        facts = _manifest_facts(manifest)
        media_paths = [self.package_dir / path for path in facts["media"]]
        srt_path = self.package_dir / manifest["subtitles"]
        media_button = self._control("import_media_button")
        self._exists(media_button)
        media_button.click_input()
        self._exists(self._control("file_dialog"))
        file_input = self._control("file_name_input")
        self._exists(file_input)
        file_input.set_edit_text(
            " ".join(f'"{path.resolve(strict=True)}"' for path in media_paths)
        )
        confirm = self._control("file_confirm")
        self._exists(confirm)
        confirm.click_input()
        srt_button = self._control("import_srt_button")
        self._exists(srt_button)
        srt_button.click_input()
        self._exists(self._control("file_dialog"))
        file_input = self._control("file_name_input")
        self._exists(file_input)
        file_input.set_edit_text(str(srt_path.resolve(strict=True)))
        confirm = self._control("file_confirm")
        self._exists(confirm)
        confirm.click_input()
        imported = all(
            self._exists(self._control("imported_media_item", media_name=path.name))
            for path in media_paths
        )
        srt_imported = self._exists(
            self._control("imported_srt", srt_name=srt_path.name)
        )
        return {
            "step": "import_media_srt",
            "verified": imported and srt_imported,
            "media_count": len(media_paths) if imported else 0,
            "srt_imported": srt_imported,
        }

    def _assemble_order(self, manifest):
        facts = _manifest_facts(manifest)
        placements = []
        for start, _, _, track_type, segment in facts["segments"]:
            media = self._control(
                "media_item", media_name=Path(segment["path"]).name
            )
            self._exists(media)
            track = self._control(f"{track_type}_track")
            self._exists(track)
            rectangle = track.rectangle()
            destination = (
                round(self.origin_x + start / 1_000_000 * self.pixels_per_second),
                round((rectangle.top + rectangle.bottom) / 2),
            )
            end_x = (
                self.origin_x
                + (start + segment["duration_us"])
                / 1_000_000 * self.pixels_per_second
            )
            if not (
                rectangle.left <= destination[0] <= rectangle.right
                and rectangle.left <= end_x <= rectangle.right
                and rectangle.top <= destination[1] <= rectangle.bottom
            ):
                raise ValueError("timeline placement outside native track")
            placements.append((media, destination))
        for media, destination in placements:
            media.drag_mouse_input(dst=destination)
        snapshot = self._native_timeline_snapshot(manifest)
        return {
            "step": "assemble_order",
            "verified": self._snapshot_matches(snapshot, facts),
            "native_snapshot": snapshot,
        }

    def _save(self, manifest):
        self.send_keys("^s")
        marker = self._control("save_marker")
        visible = self._exists(marker)
        text = marker.window_text() if visible else ""
        return {
            "step": "save",
            "verified": text == self.saved_text,
            "save_marker": text,
        }

    def _reopen(self, manifest):
        back = self._control("back_to_projects")
        self._exists(back)
        back.click_input()
        projects = self._exists(self._control("projects_page"))
        card = self._control("draft_card", draft_name=manifest["draft_name"])
        self._exists(card)
        card.double_click_input()
        identity = self._control("draft_identity", draft_name=manifest["draft_name"])
        native_id = identity.window_text() if self._exists(identity) else ""
        facts = _manifest_facts(manifest)
        snapshot = self._native_timeline_snapshot(manifest)
        persisted = self._snapshot_matches(snapshot, facts)
        return {
            "step": "reopen",
            "verified": projects and native_id == manifest["draft_name"] and persisted,
            "reopened": native_id == manifest["draft_name"],
            "native_draft_id": native_id,
            "persisted": persisted,
            "native_snapshot": snapshot,
        }

    def _verify_tracks(self, manifest):
        facts = _manifest_facts(manifest)
        snapshot = self._native_timeline_snapshot(manifest)
        actual = {
            kind: len(snapshot["tracks"][kind])
            for kind in ("video", "overlay", "voice", "music")
        }
        actual["subtitle"] = len(snapshot["subtitle"])
        editable = {
            kind: all(item["editable"] for item in snapshot["tracks"][kind])
            for kind in ("video", "overlay", "voice", "music")
        }
        editable["subtitle"] = bool(snapshot["subtitle"]) and all(
            item["editable"] for item in snapshot["subtitle"]
        )
        identity = self._control("draft_identity", draft_name=manifest["draft_name"])
        native_id = identity.window_text() if self._exists(identity) else ""
        verified = (
            self._snapshot_matches(snapshot, facts)
            and all(editable.values())
            and native_id == manifest["draft_name"]
        )
        return {
            "step": "verify_tracks",
            "verified": verified,
            "track_counts": actual,
            "editable": editable,
            "reopened": native_id == manifest["draft_name"],
            "native_draft_id": native_id,
            "native_snapshot": snapshot,
        }

    def _native_timeline_snapshot(self, manifest):
        tracks = {}
        for kind in ("video", "overlay", "voice", "music"):
            clips = []
            for clip in self._control(f"{kind}_track").children():
                rectangle = clip.rectangle()
                clips.append({
                    "media_name": clip.window_text(),
                    "start_us": round(
                        (rectangle.left - self.origin_x)
                        / self.pixels_per_second * 1_000_000
                    ),
                    "duration_us": round(
                        (rectangle.right - rectangle.left)
                        / self.pixels_per_second * 1_000_000
                    ),
                    "editable": clip.is_enabled(),
                })
            tracks[kind] = sorted(clips, key=lambda item: item["start_us"])
        subtitle = [
            {"text": child.window_text(), "editable": child.is_enabled()}
            for child in self._control("subtitle_track").children()
        ]
        return {"tracks": tracks, "subtitle": subtitle}

    def _snapshot_matches(self, snapshot, facts):
        return _snapshot_matches_manifest(snapshot, facts, self.tolerance_us)

    def capture_failure(self, video_id):
        evidence = _trusted_directory(self.package_dir, "evidence", create=True)
        target = evidence / f"{video_id}.png"
        temporary = evidence / f"{video_id}.tmp.png"
        if target.exists() or target.is_symlink() or temporary.exists() or temporary.is_symlink():
            raise ValueError("unsafe screenshot target")
        try:
            self.window.capture_as_image().save(str(temporary))
            with temporary.open("rb") as stream:
                import os
                os.fsync(stream.fileno())
            temporary.replace(target)
            return target
        except Exception:
            temporary.unlink(missing_ok=True)
            raise


def _windows_backend(profile, package_dir):
    # Optional dependency is imported only after native Windows probes pass.
    if not isinstance(profile, dict):
        raise ValueError("verified JianYing profile required")
    from pywinauto import Desktop  # type: ignore
    from pywinauto.keyboard import send_keys  # type: ignore

    return _PywinautoBackend(
        Path(package_dir), profile,
        Desktop(backend="uia"), send_keys,
    )


def _relative_evidence(path, package_dir: Path):
    try:
        return Path(path).resolve(strict=True).relative_to(package_dir.resolve(strict=True)).as_posix()
    except (OSError, ValueError, TypeError):
        return None


def _valid_state(
    state: dict,
    video_id: str,
    manifest: dict,
    tolerance_us: int,
    saved_text: str,
) -> bool:
    completed = state.get("completed_steps")
    evidence = state.get("evidence")
    if (
        state.get("video_id") != video_id
        or not isinstance(completed, list)
        or completed != list(STEPS[:len(completed)])
        or not isinstance(evidence, dict)
        or set(evidence) != set(completed)
        or any(
            not isinstance(evidence[step], dict)
            or evidence[step].get("verified") is not True
            for step in completed
        )
    ):
        return False
    facts = _manifest_facts(manifest)
    checks = {
        "create_blank_draft": lambda item: (
            item.get("blank_draft_id") == manifest["draft_name"]
        ),
        "import_media_srt": lambda item: (
            item.get("media_count") == len(facts["media"])
            and item.get("srt_imported") is True
        ),
        "assemble_order": lambda item: (
            _snapshot_matches_manifest(
                item.get("native_snapshot", {}), facts, tolerance_us
            )
        ),
        "save": lambda item: item.get("save_marker") == saved_text,
        "reopen": lambda item: (
            item.get("reopened") is True
            and item.get("persisted") is True
            and item.get("native_draft_id") == manifest["draft_name"]
            and _snapshot_matches_manifest(
                item.get("native_snapshot", {}), facts, tolerance_us
            )
        ),
        "verify_tracks": lambda item: (
            item.get("track_counts") == facts["counts"]
            and item.get("editable")
            == {
                "video": True, "overlay": True, "voice": True,
                "music": True, "subtitle": True,
            }
            and item.get("reopened") is True
            and item.get("native_draft_id") == manifest["draft_name"]
            and _snapshot_matches_manifest(
                item.get("native_snapshot", {}), facts, tolerance_us
            )
        ),
    }
    return all(checks[step](evidence[step]) for step in completed)


def _valid_manifest(manifest: dict, package_dir: Path, video_id: str) -> bool:
    def portable(value):
        if not isinstance(value, str) or Path(value).is_absolute() or ".." in Path(value).parts:
            return False
        path = package_dir / value
        try:
            return (
                path.is_file()
                and not path.is_symlink()
                and path.resolve(strict=True).is_relative_to(package_dir.resolve(strict=True))
            )
        except OSError:
            return False

    tracks = manifest.get("tracks")
    return (
        manifest.get("video_id") == video_id
        and _safe_component(manifest.get("draft_name"))
        and portable(manifest.get("subtitles"))
        and isinstance(tracks, list)
        and bool(tracks)
        and all(
            isinstance(track, dict)
            and track.get("type") in {"video", "overlay", "voice", "music"}
            and isinstance(track.get("segments"), list)
            and all(
                isinstance(segment, dict)
                and portable(segment.get("path"))
                and isinstance(segment.get("timeline_start_us"), int)
                and not isinstance(segment.get("timeline_start_us"), bool)
                and segment["timeline_start_us"] >= 0
                and isinstance(segment.get("duration_us"), int)
                and not isinstance(segment.get("duration_us"), bool)
                and segment["duration_us"] > 0
                for segment in track["segments"]
            )
            for track in tracks
        )
    )


def run_jianying_queue(package_dir: Path, probes=None, backend=None, profile_path=None) -> dict:
    profile = None
    if profile_path is not None:
        try:
            profile = _load_profile(profile_path)
        except ValueError:
            return {
                "status": "blocked",
                "environment": check_jianying_environment(probes),
                "versions": [],
                "reason": "invalid_profile",
            }
    environment = check_jianying_environment(probes, profile)
    report = {"status": "blocked", "environment": environment, "versions": []}
    if environment["status"] != "ready":
        return report
    if environment["strategy"] != "ui":
        report["reason"] = "direct_handoff_required"
        return report
    package_dir = Path(package_dir)
    if (
        package_dir.is_symlink()
        or not package_dir.is_dir()
        or not _verified_package(package_dir)
    ):
        report["reason"] = "invalid_package"
        return report
    try:
        package = json.loads((package_dir / "package.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        report["reason"] = "invalid_package"
        return report
    package_versions = package.get("versions")
    requested_count = package.get("requested_count")
    if (
        not isinstance(package_versions, list)
        or not isinstance(requested_count, int)
        or isinstance(requested_count, bool)
        or requested_count < 1
        or requested_count != len(package_versions)
        or any(
            not isinstance(item, dict)
            or not _safe_component(item.get("video_id"))
            or item.get("status") not in {"handoff_ready", "failed", "skipped"}
            for item in package_versions
        )
    ):
        report["reason"] = "invalid_package"
        return report
    order = {item["video_id"]: index for index, item in enumerate(package_versions)}
    if len(order) != len(package_versions):
        report["reason"] = "invalid_package"
        return report
    report["requested_count"] = requested_count
    ready = [
        item["video_id"] for item in package_versions
        if item["status"] == "handoff_ready"
    ]
    report["versions"] = [
        {
            "video_id": item["video_id"],
            "status": item["status"],
            "package_status": item["status"],
        }
        for item in package_versions
        if item["status"] != "handoff_ready"
    ]

    try:
        queue_root = _trusted_directory(package_dir, "queue", create=True)
    except ValueError:
        report["reason"] = "unsafe_queue"
        return report
    active_backend = backend
    for video_id in ready:
        entry = {"video_id": video_id, "status": "failed"}
        try:
            state_dir = _trusted_directory(queue_root, video_id, create=True)
            state_path = state_dir / "state.json"
            manifest = json.loads(
                (package_dir / "versions" / video_id / "manifest.json").read_text(encoding="utf-8")
            )
            if not _valid_manifest(manifest, package_dir, video_id):
                raise ValueError("invalid version manifest")
            state = (
                json.loads(state_path.read_text(encoding="utf-8"))
                if state_path.is_file()
                else {"video_id": video_id, "completed_steps": [], "evidence": {}}
            )
            tolerance_us = (
                profile["position_tolerance_us"]
                if isinstance(profile, dict)
                else 50_000
            )
            saved_text = (
                profile["saved_text"]
                if isinstance(profile, dict)
                else "Saved"
            )
            if not _valid_state(
                state, video_id, manifest, tolerance_us, saved_text
            ):
                raise ValueError("invalid queue state")
            completed = state["completed_steps"]
            if completed == list(STEPS):
                entry["status"] = "completed"
                report["versions"].append(entry)
                continue
            if active_backend is None:
                try:
                    active_backend = _windows_backend(profile, package_dir)
                except (ImportError, OSError, RuntimeError, ValueError) as error:
                    report["reason"] = type(error).__name__
                    return report
            for step in STEPS[len(completed):]:
                try:
                    evidence = active_backend.run_step(step, manifest)
                    if not isinstance(evidence, dict) or evidence.get("verified") is not True:
                        raise RuntimeError("step evidence was not verified")
                    candidate = {
                        **state,
                        "completed_steps": [*completed, step],
                        "evidence": {**state["evidence"], step: evidence},
                        "status": "in_progress",
                        "failed_step": None,
                    }
                    if not _valid_state(
                        candidate, video_id, manifest, tolerance_us, saved_text
                    ):
                        raise RuntimeError("step evidence was incomplete")
                except Exception as error:
                    entry["failed_step"] = step
                    entry["error"] = str(error)
                    try:
                        screenshot = _relative_evidence(
                            active_backend.capture_failure(video_id), package_dir
                        )
                    except Exception:
                        screenshot = None
                    if screenshot:
                        entry["failure_screenshot"] = screenshot
                    state.update(status="failed", failed_step=step)
                    _write_json(state_path, state)
                    break
                state = candidate
                completed = state["completed_steps"]
                _write_json(state_path, state)
            else:
                state["status"] = "completed"
                _write_json(state_path, state)
                entry["status"] = "completed"
        except (AttributeError, KeyError, OSError, TypeError, ValueError, json.JSONDecodeError) as error:
            entry.update(failed_step="load", error=str(error))
        report["versions"].append(entry)
    report["status"] = (
        "completed"
        if len(report["versions"]) == requested_count
        and all(item["status"] == "completed" for item in report["versions"])
        else "needs_attention"
    )
    report["versions"].sort(key=lambda item: order[item["video_id"]])
    _write_json(package_dir / "queue_report.json", report)
    return report
