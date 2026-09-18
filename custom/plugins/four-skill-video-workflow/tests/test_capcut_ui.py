import base64
import hashlib
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock


TRACKS = {
    "main_video": ["main:1"], "caption_motion": ["caption:1"],
    "dynamic_packaging": ["packaging:1"], "voiceover": ["voice:1"],
    "bgm": ["bgm:1"], "sfx": ["sfx:silence"],
}
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class Driver:
    def __init__(self, root, *, locked=False, dialog_at=None, no_op=False, corrupt_other=False):
        self.root = Path(root)
        self.locked = locked
        self.dialog_at = dialog_at
        self.no_op = no_op
        self.corrupt_other = corrupt_other
        self.calls = []
        self.preflights = 0
        self.enabled = {name: True for name in TRACKS}
        self.active_draft_id = None

    def execution_context(self):
        return {
            "provider": "openai_computer_use", "tool_identity": "computer-use-client.mjs@1.0.1000550",
            "run_id": "run_12345678", "session_id": "session_12345678",
            "observed_at": "2026-08-04T01:02:03Z",
        }

    def preflight(self, expected_version):
        self.preflights += 1
        self.calls.append("preflight")
        return {
            "screen_unlocked": not self.locked, "app_version": expected_version,
            "unknown_dialog": "upgrade" if self.dialog_at == self.preflights else None,
            "focused_app": "com.lemon.lvoverseas", "active_draft_id": self.active_draft_id,
        }

    def open_draft(self, draft_path):
        self.calls.append("open_draft")
        self.active_draft_id = Path(draft_path).name
        self.last_draft_id = self.active_draft_id

    def read_tracks(self):
        self.calls.append("read_tracks")
        visible = {name: list(refs) if self.enabled[name] else [] for name, refs in TRACKS.items()}
        if self.corrupt_other and not self.enabled["caption_motion"]:
            visible["main_video"] = []
        return visible

    def set_track_enabled(self, track, enabled):
        self.calls.append(f"toggle:{track}:{enabled}")
        if not self.no_op:
            self.enabled[track] = enabled

    def save(self): self.calls.append("save")
    def close(self): self.calls.append("close"); setattr(self, "active_draft_id", None)
    def reopen(self): self.calls.append("reopen"); setattr(self, "active_draft_id", self.last_draft_id)
    def finish(self): self.calls.append("finish"); setattr(self, "active_draft_id", None)

    def screenshot(self, name):
        self.calls.append(f"screenshot:{name}")
        path = self.root / "reviews" / "gate_06" / "screenshots" / f"{name}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(PNG)
        return path.relative_to(self.root).as_posix()


def context(root):
    spec = Path(root) / "artifacts" / "08_capcut" / "specs" / "version_001.json"
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text('{"tracks":[]}', encoding="utf-8")
    return {
        "job_root": str(root), "variant_id": "version_001",
        "spec_path": spec.relative_to(root).as_posix(),
        "spec_sha256": hashlib.sha256(spec.read_bytes()).hexdigest(),
        "runtime_sha256": "a" * 64, "node_sha256": "b" * 64,
        "template_sha256": "c" * 64, "app_bundle_id": "com.lemon.lvoverseas",
        "published_path": str(Path(root) / "published" / "draft"),
        "transition_native_status": "not_verified_native",
        "scope_constraints": ["transition_motion_excluded_from_native_gate"],
    }


class SampleHost:
    provider = "openai_computer_use"
    tool_identity = "computer-use-client.mjs@1.0.1000550"

    def __init__(self, root, *, error=None):
        self.root = Path(root)
        self.error = error
        self.requested = []
        self.driver = None

    def preflight(self, profile):
        if self.error:
            raise self.error
        return {
            "screen_unlocked": True, "app_version": profile["app"]["version"],
            "unknown_dialog": None, "focused_app": profile["app"]["bundle_id"],
        }

    def driver_for(self, variant_id, staged_path, job_root, *, gui_path=None):
        self.requested.append((variant_id, Path(staged_path), Path(gui_path)))
        self.driver = Driver(job_root)
        return self.driver


def gui_sample_fixture(root):
    artifact = root / "artifacts" / "08_capcut"
    specs = artifact / "specs"; specs.mkdir(parents=True)
    drafts = root / "drafts"; drafts.mkdir()
    source = root / "inputs" / "source.mp4"; source.parent.mkdir(); source.write_bytes(b"approved-source")
    sha = "a" * 64
    variants = []
    for index in range(1, 6):
        variant_id = f"version_{index:03d}"
        spec = specs / f"{variant_id}.json"; spec.write_text("{}", encoding="utf-8")
        check = specs / f"{variant_id}.check.json"; check.write_text("{}", encoding="utf-8")
        draft = drafts / f"draft_{index:03d}"; draft.mkdir(); (draft / "draft_info.json").write_text(variant_id, encoding="utf-8")
        variants.append({
            "variant_id": variant_id,
            "spec_path": spec.relative_to(root).as_posix(),
            "spec_sha256": hashlib.sha256(spec.read_bytes()).hexdigest(),
            "check_path": check.relative_to(root).as_posix(),
            "check_sha256": hashlib.sha256(check.read_bytes()).hexdigest(),
            "logical_tracks": {name: {"element_refs": refs} for name, refs in TRACKS.items()},
            "transition_motion": {
                "native_verification_status": "not_verified_native",
            },
            "draft_name": draft.name, "draft_path": str(draft), "draft_sha256": sha,
            "gui_evidence_path": None, "gui_evidence_sha256": None, "status": "deferred",
        })
    handoff = {
        "profile": {
            "app": {"bundle_id": "com.lemon.lvoverseas", "version": "9.1.0"},
            "runtime": {"requested_path": "/runtime", "node_path": "/node", "sha256": sha, "node_sha256": sha},
            "template": {"path": "/template", "sha256": sha}, "drafts_root": str(drafts),
        },
        "variants": variants,
        "verification": {"deterministic_status": "passed", "gui_sample_status": "deferred", "sample_variant_id": "version_003"},
        "status": "deferred", "blocker": "computer_use_window_channel_unavailable",
    }
    (artifact / "handoff.json").write_text(json.dumps(handoff), encoding="utf-8")
    return handoff, source


class CapCutUiTests(unittest.TestCase):
    def test_modern_capcut_mirror_uses_compiled_timeline_id(self):
        from tiktok_remix.editor_handoff import _sync_modern_capcut_timeline

        with tempfile.TemporaryDirectory() as temporary:
            draft = Path(temporary) / "draft_001"
            old_id, new_id = "old-timeline-id", "new-timeline-id"
            nested = draft / "Timelines" / old_id
            nested.mkdir(parents=True)
            stale_mini = nested / "attachment" / "patch" / "mini_draft.json"
            stale_mini.parent.mkdir(parents=True)
            stale_mini.write_text(json.dumps({"mini_draft_data": {"draft": {"id": old_id}}}), encoding="utf-8")
            compiled = {
                "id": new_id, "name": "draft_001", "duration": 37_000_000,
                "tracks": [{"type": "video", "segments": []}], "materials": {},
            }
            blank = {"id": old_id, "name": "", "duration": 0, "tracks": [], "materials": {}}
            for path, payload in (
                (draft / "draft_info.json", compiled),
                (draft / "template-2.tmp", compiled),
                (nested / "draft_info.json", blank),
                (nested / "template-2.tmp", blank),
                (nested / "template.tmp", blank),
                (draft / "Timelines" / "project.json", {
                    "id": "old-project", "main_timeline_id": old_id,
                    "timelines": [{"id": old_id, "name": "时间线01"}],
                }),
                (draft / "timeline_layout.json", {
                    "dockItems": [{"timelineIds": [old_id], "timelineNames": ["时间线01"]}],
                }),
                (draft / "draft_meta_info.json", {
                    "draft_id": "old-draft", "draft_name": "old",
                    "draft_fold_path": "/old", "draft_json_file": "/old/draft_info.json",
                    "tm_duration": 0, "draft_timeline_materials_size_": 12345,
                }),
            ):
                path.write_text(json.dumps(payload), encoding="utf-8")

            _sync_modern_capcut_timeline(draft)

            current = draft / "Timelines" / new_id
            self.assertFalse(nested.exists())
            self.assertFalse((current / "attachment" / "patch" / "mini_draft.json").exists())
            self.assertEqual((current / "draft_info.json").read_bytes(), (draft / "draft_info.json").read_bytes())
            self.assertEqual((current / "template-2.tmp").read_bytes(), (draft / "template-2.tmp").read_bytes())
            project = json.loads((draft / "Timelines" / "project.json").read_text())
            self.assertEqual(project["id"], new_id)
            self.assertEqual(project["main_timeline_id"], new_id)
            self.assertEqual([item["id"] for item in project["timelines"]], [new_id])
            layout = json.loads((draft / "timeline_layout.json").read_text())
            self.assertEqual(layout["dockItems"][0]["timelineIds"], [new_id])
            meta = json.loads((draft / "draft_meta_info.json").read_text())
            self.assertEqual(meta["draft_id"], new_id)
            self.assertEqual(meta["draft_name"], "draft_001")
            self.assertEqual(meta["draft_fold_path"], str(draft.resolve()))
            self.assertEqual(meta["draft_json_file"], str((draft / "draft_info.json").resolve()))
            self.assertEqual(meta["tm_duration"], 37_000_000)
            self.assertEqual(meta["draft_timeline_materials_size_"], 12345)

    def test_modern_capcut_draft_does_not_use_legacy_register(self):
        from tiktok_remix.editor_handoff import _register_capcut_draft

        with tempfile.TemporaryDirectory() as temporary:
            draft = Path(temporary)
            (draft / "draft_info.json").write_text("{}", encoding="utf-8")
            profile = {"runtime": {"requested_path": "/unused/capcut-cli"}}
            with mock.patch("tiktok_remix.editor_handoff.subprocess.run") as run:
                _register_capcut_draft(draft, profile)

            run.assert_not_called()

    def test_rebind_modern_capcut_metadata_after_move(self):
        from tiktok_remix.editor_handoff import _rebind_modern_capcut_metadata

        with tempfile.TemporaryDirectory() as temporary:
            draft = Path(temporary) / "published" / "draft_001"
            draft.mkdir(parents=True)
            compiled = {
                "id": "new-timeline-id", "name": "draft_001",
                "duration": 37_000_000, "tracks": [
                    {"type": "video", "segments": []} for _ in range(7)
                ],
                "materials": {"videos": [{
                    "path": "/staging/original_name/assets/video/clip.mp4",
                }]},
            }
            (draft / "draft_info.json").write_text(json.dumps(compiled), encoding="utf-8")
            (draft / "template-2.tmp").write_text(json.dumps(compiled), encoding="utf-8")
            nested = draft / "Timelines" / "new-timeline-id"
            nested.mkdir(parents=True)
            (nested / "draft_info.json").write_text("{}", encoding="utf-8")
            (nested / "template-2.tmp").write_text("{}", encoding="utf-8")
            (draft / "Timelines" / "project.json").write_text(json.dumps({
                "id": "new-timeline-id", "main_timeline_id": "new-timeline-id",
                "timelines": [{"id": "new-timeline-id"}],
            }), encoding="utf-8")
            (draft / "timeline_layout.json").write_text(json.dumps({
                "dockItems": [{"timelineIds": ["new-timeline-id"]}],
            }), encoding="utf-8")
            asset = draft / "assets" / "video" / "clip.mp4"
            asset.parent.mkdir(parents=True)
            asset.write_bytes(b"media")
            (draft / "draft_meta_info.json").write_text(json.dumps({
                "draft_id": "new-timeline-id", "draft_name": "draft_001",
                "draft_fold_path": "/staging/original_name",
                "draft_json_file": "/staging/original_name/draft_info.json",
                "draft_root_path": "/staging", "tm_duration": 37_000_000,
                "draft_timeline_materials_size_": 12345,
            }), encoding="utf-8")

            _rebind_modern_capcut_metadata(draft)

            meta = json.loads((draft / "draft_meta_info.json").read_text())
            self.assertEqual(meta["draft_fold_path"], str(draft.resolve()))
            self.assertEqual(meta["draft_json_file"], str((draft / "draft_info.json").resolve()))
            self.assertEqual(meta["draft_root_path"], str(draft.parent.resolve()))
            self.assertEqual(meta["draft_timeline_materials_size_"], 12345)
            rebound = json.loads((draft / "draft_info.json").read_text())
            self.assertEqual(
                rebound["materials"]["videos"][0]["path"],
                str(draft.resolve() / "assets" / "video" / "clip.mp4"),
            )
            self.assertEqual((nested / "draft_info.json").read_bytes(), (draft / "draft_info.json").read_bytes())
            self.assertEqual((nested / "template-2.tmp").read_bytes(), (draft / "template-2.tmp").read_bytes())

            from tiktok_remix.editor_handoff import _validate_capcut_draft
            mini = nested / "attachment" / "patch" / "mini_draft.json"
            mini.parent.mkdir(parents=True)
            mini.write_text(json.dumps({"mini_draft_data": {
                "header": {"draft_id": "new-timeline-id"},
                "draft": {"id": "new-timeline-id", "tracks": [
                    {"type": "video", "segments": []} for _ in range(7)
                ]},
            }}), encoding="utf-8")
            _validate_capcut_draft(draft.resolve(), "draft_001")
            rebound = json.loads((draft / "draft_info.json").read_text())
            rebound["materials"]["videos"][0]["path"] = "##_draftpath_placeholder_test1234_##/assets/video/clip.mp4"
            (draft / "draft_info.json").write_text(json.dumps(rebound), encoding="utf-8")
            for mirror in (draft / "template-2.tmp", nested / "draft_info.json", nested / "template-2.tmp"):
                mirror.write_bytes((draft / "draft_info.json").read_bytes())
            _validate_capcut_draft(draft.resolve(), "draft_001")
            _rebind_modern_capcut_metadata(draft)
            normalized = json.loads((draft / "draft_info.json").read_text())
            self.assertEqual(normalized["materials"]["videos"][0]["path"], str(asset.resolve()))
            (draft / "timeline_layout.json").write_text(json.dumps({
                "dockItems": [{"timelineIds": ["old-timeline-id"]}],
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "mirror"):
                _validate_capcut_draft(draft.resolve(), "draft_001")

    def test_file_host_adapter_round_trips_computer_use_request(self):
        from tiktok_remix.capcut_ui import FileComputerUseHost

        with tempfile.TemporaryDirectory() as temporary:
            exchange = Path(temporary)

            def worker():
                request_path = exchange / "request.json"
                while not request_path.exists():
                    time.sleep(0.01)
                request = json.loads(request_path.read_text(encoding="utf-8"))
                self.assertEqual(request["action"], "preflight")
                response = {
                    "request_id": request["request_id"],
                    "status": "ok",
                    "result": {
                        "screen_unlocked": True,
                        "app_version": "9.1.0",
                        "unknown_dialog": None,
                        "focused_app": "com.lemon.lvoverseas",
                    },
                }
                (exchange / "response.tmp").write_text(json.dumps(response), encoding="utf-8")
                (exchange / "response.tmp").replace(exchange / "response.json")

            thread = threading.Thread(target=worker)
            thread.start()
            host = FileComputerUseHost(exchange, timeout=1)
            result = host.preflight({"app": {"version": "9.1.0"}})
            thread.join()

        self.assertTrue(result["screen_unlocked"])
        self.assertEqual(host.provider, "openai_computer_use")
        self.assertEqual(host.tool_identity, "computer-use-client.mjs@1.0.1000550")

    def test_file_host_driver_exposes_required_capcut_actions(self):
        from tiktok_remix.capcut_ui import FileComputerUseHost

        actions = [
            "execution_context", "driver_preflight", "open_draft", "read_tracks",
            "set_track_enabled", "save", "close", "reopen", "screenshot", "finish",
        ]
        results = {
            "execution_context": {
                "provider": "openai_computer_use",
                "tool_identity": "computer-use-client.mjs@1.0.1000550",
                "run_id": "run_12345678", "session_id": "session_12345678",
                "observed_at": "2026-08-04T01:02:03Z",
            },
            "driver_preflight": {
                "screen_unlocked": True, "app_version": "9.1.0", "unknown_dialog": None,
                "focused_app": "com.lemon.lvoverseas", "active_draft_id": "draft_001",
            },
            "read_tracks": TRACKS,
            "screenshot": "reviews/gate_06/screenshot.png",
        }
        with tempfile.TemporaryDirectory() as temporary:
            exchange = Path(temporary)

            def worker():
                previous = None
                for expected in actions:
                    request_path = exchange / "request.json"
                    while True:
                        try:
                            request = json.loads(request_path.read_text(encoding="utf-8"))
                        except (FileNotFoundError, json.JSONDecodeError):
                            time.sleep(0.01)
                            continue
                        if request["request_id"] != previous:
                            break
                        time.sleep(0.01)
                    previous = request["request_id"]
                    self.assertEqual(request["action"], expected)
                    if expected == "open_draft":
                        self.assertEqual(request["payload"]["gui_path"], str((exchange / "gui" / "draft_001").resolve()))
                    response = {
                        "request_id": request["request_id"], "status": "ok",
                        "result": results.get(expected),
                    }
                    (exchange / "response.tmp").write_text(json.dumps(response), encoding="utf-8")
                    (exchange / "response.tmp").replace(exchange / "response.json")

            thread = threading.Thread(target=worker)
            thread.start()
            host = FileComputerUseHost(exchange, timeout=1)
            driver = host.driver_for(
                "version_001", Path(temporary) / "draft_001", Path(temporary),
                gui_path=exchange / "gui" / "draft_001",
            )
            self.assertEqual(driver.execution_context()["run_id"], "run_12345678")
            self.assertEqual(driver.preflight("9.1.0")["active_draft_id"], "draft_001")
            driver.open_draft(Path(temporary) / "draft_001")
            self.assertEqual(driver.read_tracks(), TRACKS)
            driver.set_track_enabled("caption_motion", False)
            driver.save(); driver.close(); driver.reopen()
            self.assertEqual(driver.screenshot("before"), "reviews/gate_06/screenshot.png")
            driver.finish()
            thread.join()

    def test_verify_proves_target_only_toggle_changes_and_reopen(self):
        from tiktok_remix.capcut_ui import HostReportedGuiEvidence, verify_capcut_draft

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            draft = root / "draft"; draft.mkdir(); (draft / "draft_info.json").write_text('{"tracks":[]}', encoding="utf-8")
            driver = Driver(root)
            result = verify_capcut_draft(draft, "9.1.0", driver, root / "capcut.lock", TRACKS, context(root))

        self.assertIsInstance(result, HostReportedGuiEvidence)
        payload = result.payload
        self.assertEqual(payload["trust_level"], "host_reported_unverified")
        self.assertEqual(payload["transition_native_status"], "not_verified_native")
        self.assertEqual(
            payload["scope_constraints"],
            ["transition_motion_excluded_from_native_gate"],
        )
        self.assertNotEqual(payload["transition_native_status"], "verified_native")
        self.assertEqual(payload["snapshots"]["caption_off"]["caption_motion"], [])
        self.assertEqual(payload["snapshots"]["caption_off"]["main_video"], ["main:1"])
        self.assertEqual(payload["snapshots"]["packaging_off"]["dynamic_packaging"], [])
        self.assertEqual(payload["snapshots"]["caption_restored"], TRACKS)
        self.assertEqual(payload["snapshots"]["packaging_restored"], TRACKS)
        self.assertEqual(payload["snapshots"]["reopened"], TRACKS)
        self.assertGreaterEqual(driver.preflights, 20)

    def test_verify_rejects_no_op_toggle_or_collateral_track_change(self):
        from tiktok_remix.capcut_ui import verify_capcut_draft

        for driver_kwargs in ({"no_op": True}, {"corrupt_other": True}):
            with self.subTest(driver_kwargs=driver_kwargs), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary); draft = root / "draft"; draft.mkdir(); (draft / "draft_info.json").write_text('{"tracks":[]}', encoding="utf-8")
                with self.assertRaisesRegex(RuntimeError, "toggle_readback_mismatch"):
                    verify_capcut_draft(draft, "9.1.0", Driver(root, **driver_kwargs), root / "lock", TRACKS, context(root))

    def test_verify_checks_lock_dialog_focus_and_version_around_every_step(self):
        from tiktok_remix.capcut_ui import verify_capcut_draft

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); draft = root / "draft"; draft.mkdir(); (draft / "draft_info.json").write_text('{"tracks":[]}', encoding="utf-8")
            driver = Driver(root, dialog_at=9)
            with self.assertRaisesRegex(RuntimeError, "unknown_dialog"):
                verify_capcut_draft(draft, "9.1.0", driver, root / "lock", TRACKS, context(root))
            self.assertNotIn("save", driver.calls)

    def test_verify_stops_before_clicking_when_screen_locked(self):
        from tiktok_remix.capcut_ui import verify_capcut_draft

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); draft = root / "draft"; draft.mkdir(); (draft / "draft_info.json").write_text('{"tracks":[]}', encoding="utf-8")
            driver = Driver(root, locked=True)
            with self.assertRaisesRegex(RuntimeError, "screen_locked"):
                verify_capcut_draft(draft, "9.1.0", driver, root / "lock", TRACKS, context(root))
            self.assertEqual(driver.calls, ["preflight"])

    def test_verify_rejects_flattened_or_shared_caption_packaging_elements(self):
        from tiktok_remix.capcut_ui import verify_capcut_draft

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); draft = root / "draft"; draft.mkdir(); (draft / "draft_info.json").write_text('{"tracks":[]}', encoding="utf-8")
            invalid = dict(TRACKS, caption_motion=["shared:1"], dynamic_packaging=["shared:1"])
            with self.assertRaisesRegex(ValueError, "independent"):
                verify_capcut_draft(draft, "9.1.0", Driver(root), root / "lock", invalid, context(root))

    def test_gui_sample_timeout_is_deferred_without_changing_five_drafts_or_source(self):
        from tiktok_remix.editor_handoff import _run_capcut_gui_sample

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            handoff, source = gui_sample_fixture(root)
            before_drafts = {
                item["variant_id"]: (Path(item["draft_path"]) / "draft_info.json").read_bytes()
                for item in handoff["variants"]
            }
            source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
            host = SampleHost(root, error=TimeoutError("computer_use_worker_timeout:preflight"))
            with mock.patch("tiktok_remix.editor_handoff.capcut_template_sha256", return_value="a" * 64), \
                 mock.patch("tiktok_remix.editor_handoff._validate_capcut_draft"), \
                 mock.patch("tiktok_remix.framework.schema_matches", return_value=True):
                result = _run_capcut_gui_sample(root, host)

            current = json.loads((root / "artifacts" / "08_capcut" / "handoff.json").read_text())
            review = json.loads((root / "reviews" / "gate_06" / "preflight.json").read_text())
            self.assertEqual(result, {
                "status": "deferred", "sample_variant_id": "version_003",
                "reason": "computer_use_window_channel_unavailable",
                "error": "computer_use_worker_timeout:preflight",
            })
            self.assertEqual(current["verification"]["deterministic_status"], "passed")
            self.assertEqual(current["verification"]["gui_sample_status"], "deferred")
            self.assertEqual(
                {item["variant_id"]: (Path(item["draft_path"]) / "draft_info.json").read_bytes() for item in current["variants"]},
                before_drafts,
            )
            self.assertTrue(all(item["gui_evidence_path"] is None for item in current["variants"]))
            self.assertEqual(review["gui_error"], "computer_use_worker_timeout:preflight")
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), source_hash)

    def test_gui_channel_failure_is_retried_once_then_deferred(self):
        from tiktok_remix.editor_handoff import _run_capcut_gui_sample

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            gui_sample_fixture(root)

            class RetryHost(SampleHost):
                attempts = 0

                def preflight(self, profile):
                    self.attempts += 1
                    raise TimeoutError("computer_use_worker_timeout:preflight")

            host = RetryHost(root)
            with mock.patch("tiktok_remix.framework.schema_matches", return_value=True):
                result = _run_capcut_gui_sample(root, host)
            review = json.loads((root / "reviews/gate_06/preflight.json").read_text())
            self.assertEqual(result["status"], "deferred")
            self.assertEqual(host.attempts, 2)
            self.assertEqual(review["gui_attempts"], 2)

    def test_coordinate_window_channel_failure_is_deferred_and_keeps_raw_error(self):
        from tiktok_remix.capcut_ui import classify_capcut_gui_error

        raw = "capcut_coordinate_window_unavailable:5"
        self.assertEqual(classify_capcut_gui_error(RuntimeError(raw)), {
            "status": "deferred",
            "reason": "computer_use_window_channel_unavailable",
            "error": raw,
        })

    def test_gui_error_code_is_stable_for_channel_and_state_failures(self):
        from tiktok_remix.capcut_ui import capcut_gui_error_code

        self.assertEqual(
            capcut_gui_error_code(RuntimeError("windowNotFoundAtPosition")),
            "window_not_found",
        )
        self.assertEqual(
            capcut_gui_error_code(RuntimeError("capcut_track_readback_mismatch")),
            "state_drift",
        )
        self.assertEqual(
            capcut_gui_error_code(RuntimeError("draft_media_binding_mismatch")),
            "draft_media_binding",
        )

    def test_file_host_rejects_actions_outside_the_single_worker_protocol(self):
        from tiktok_remix.capcut_ui import FileComputerUseHost

        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ValueError, "unsupported Computer Use action"):
                FileComputerUseHost(Path(temporary), timeout=1)._request("guess_coordinate", {})

    def test_gui_calibration_record_is_job_local_and_carries_observed_window_facts(self):
        from tiktok_remix.capcut_ui import write_capcut_gui_calibration

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = write_capcut_gui_calibration(
                root,
                {"app": {"bundle_id": "com.lemon.lvoverseas", "version": "9.1.0"}},
                {
                    "screen_unlocked": True,
                    "focused_app": "com.lemon.lvoverseas",
                    "app_version": "9.1.0",
                    "unknown_dialog": None,
                    "screenshot_dimensions": {"width": 1440, "height": 900},
                    "display_scale": 2,
                    "timeline_layout_sha256": "a" * 64,
                },
            )
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(path, (root / "artifacts" / "08_capcut" / "gui_calibration.json").resolve())
            self.assertEqual(payload["observed"]["focused_app"], "com.lemon.lvoverseas")
            self.assertEqual(payload["observed"]["screenshot_dimensions"]["width"], 1440)

    def test_gui_calibration_refresh_preserves_manual_track_mapping(self):
        from tiktok_remix.capcut_ui import write_capcut_gui_calibration

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "artifacts" / "08_capcut" / "gui_calibration.json"
            path.parent.mkdir(parents=True)
            mapping = {"caption_motion": {"native_index": 5, "x": 64, "y": 437}}
            path.write_text(json.dumps({"track_controls": mapping}), encoding="utf-8")
            payload = json.loads(write_capcut_gui_calibration(root, {}, {}).read_text(encoding="utf-8"))
            self.assertEqual(payload["status"], "calibrated")
            self.assertEqual(payload["track_controls"], mapping)

    def test_gui_sample_passes_one_variant_with_complete_toggle_and_reopen_evidence(self):
        from tiktok_remix.editor_handoff import _run_capcut_gui_sample

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            gui_sample_fixture(root)
            host = SampleHost(root)
            with mock.patch("tiktok_remix.editor_handoff.capcut_runtime_identity", side_effect=lambda *_: {
                    "requested_path": "/runtime", "node_path": "/node", "sha256": "a" * 64, "node_sha256": "a" * 64,
                 }), \
                 mock.patch("tiktok_remix.editor_handoff.capcut_template_sha256", return_value="a" * 64), \
                 mock.patch("tiktok_remix.editor_handoff._validate_capcut_draft"), \
                 mock.patch("tiktok_remix.framework.schema_matches", return_value=True):
                result = _run_capcut_gui_sample(root, host)

            handoff = json.loads((root / "artifacts" / "08_capcut" / "handoff.json").read_text())
            evidence_files = list((root / "artifacts" / "08_capcut" / "gui_evidence").glob("*.json"))
            self.assertEqual(result["status"], "passed", result)
            evidence = json.loads(evidence_files[0].read_text())
            self.assertEqual([item[0] for item in host.requested], ["version_003"])
            self.assertEqual([path.name for path in evidence_files], ["version_003.json"])
            self.assertEqual(
                [step["name"] for step in evidence["steps"]],
                [
                    "open_draft", "read_initial", "screenshot_before", "caption_off", "read_caption_off",
                    "caption_on", "read_caption_restored", "packaging_off", "read_packaging_off",
                    "packaging_on", "read_packaging_restored", "save", "close", "reopen",
                    "read_reopened", "screenshot_after",
                ],
            )
            sample = next(item for item in handoff["variants"] if item["variant_id"] == "version_003")
            self.assertIsNotNone(sample["gui_evidence_path"])
            self.assertTrue(all(
                item["gui_evidence_path"] is None
                for item in handoff["variants"] if item["variant_id"] != "version_003"
            ))
            self.assertEqual(handoff["verification"]["gui_sample_status"], "passed")

    def test_finalize_rejects_caller_forged_dict_fake_drafts_and_one_byte_screenshot(self):
        from tiktok_remix.editor_handoff import finalize_capcut_handoff

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            drafts = root / "drafts"; drafts.mkdir()
            artifact = root / "artifacts" / "08_capcut"; artifact.mkdir(parents=True)
            review = root / "reviews" / "gate_06"; review.mkdir(parents=True)
            variants, forged = [], {}
            screenshot = review / "fake.png"; screenshot.write_bytes(b"x")
            for index in range(1, 6):
                variant_id = f"version_{index:03d}"
                draft = drafts / f"draft_{index:03d}"; draft.mkdir(); (draft / "fake.json").write_text("{}")
                spec = artifact / f"{variant_id}.json"; spec.write_text("{}")
                check = artifact / f"{variant_id}.check.json"; check.write_text("{}")
                variants.append({
                    "variant_id": variant_id, "spec_path": spec.relative_to(root).as_posix(),
                    "spec_sha256": hashlib.sha256(spec.read_bytes()).hexdigest(),
                    "check_path": check.relative_to(root).as_posix(), "check_sha256": hashlib.sha256(check.read_bytes()).hexdigest(),
                    "logical_tracks": {name: {"element_refs": refs} for name, refs in TRACKS.items()},
                    "transition_motion": {
                        "native_verification_status": "not_verified_native",
                    },
                    "draft_name": draft.name, "draft_path": None, "draft_sha256": None, "gui_evidence_path": None, "gui_evidence_sha256": None, "status": "preparing",
                })
                forged[variant_id] = {
                    "status": "awaiting_gate_06", "draft_path": str(draft), "track_readback": TRACKS,
                    "screenshot": screenshot.relative_to(root).as_posix(),
                    "checks": ["caption_toggle", "dynamic_packaging_toggle", "save_close_reopen"],
                }
            handoff = {
                "schema_version": "1.0.0", "artifact_id": "capcut_handoff", "job_id": "job",
                "revision": 1, "generated_at": "2026-08-04T01:00:00Z",
                "produced_by": {"stage": "08_capcut_final", "module": "tiktok-smart-remixer", "version": "2.0.0"},
                "input_refs": [{"ref_type": "artifact", "ref_id": "a", "revision": 1}, {"ref_type": "artifact", "ref_id": "b", "revision": 1}, {"ref_type": "template", "ref_id": "c"}],
                "extensions": {}, "version": "1.0", "required_targets": ["capcut"],
                "source_integrity": {"current": 1, "total": 1},
                "profile": {"drafts_root": str(drafts)}, "variants": variants,
                "status": "preparing", "blocker": None,
            }
            (artifact / "handoff.json").write_text(json.dumps(handoff))

            with self.assertRaisesRegex(ValueError, "host-reported GUI evidence"):
                finalize_capcut_handoff(root, forged)

    def test_finalize_writes_sample_only_final_review(self):
        from tiktok_remix.capcut_ui import HostReportedGuiEvidence
        from tiktok_remix.editor_handoff import finalize_capcut_handoff
        from tiktok_remix.editor_handoff import _json_object as real_json_object

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifact = root / "artifacts" / "08_capcut"; artifact.mkdir(parents=True)
            drafts = root / "drafts"; drafts.mkdir()
            staging = artifact / "staging"; staging.mkdir()
            review_dir = root / "reviews" / "gate_06" / "screenshots"; review_dir.mkdir(parents=True)
            sha = "a" * 64
            profile = {
                "app": {"bundle_id": "com.lemon.lvoverseas", "version": "9.1.0"},
                "runtime": {"requested_path": "/runtime", "node_path": "/node", "sha256": sha, "node_sha256": sha},
                "template": {"path": "/template", "sha256": sha}, "drafts_root": str(drafts),
            }
            expected_steps = [
                "open_draft", "read_initial", "screenshot_before", "caption_off", "read_caption_off",
                "caption_on", "read_caption_restored", "packaging_off", "read_packaging_off",
                "packaging_on", "read_packaging_restored", "save", "close", "reopen",
                "read_reopened", "screenshot_after",
            ]
            variants, results = [], {}
            for index in range(1, 6):
                variant_id = f"version_{index:03d}"
                spec = artifact / f"{variant_id}.json"; spec.write_text("{}")
                check = artifact / f"{variant_id}.check.json"; check.write_text("{}")
                draft = drafts / f"draft_{index:03d}"; draft.mkdir()
                screenshots = {}
                for name in ("before", "after"):
                    path = review_dir / f"{variant_id}_{name}.png"; path.write_bytes(PNG)
                    screenshots[name] = {"path": path.relative_to(root).as_posix(), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                bindings = {name: refs for name, refs in TRACKS.items()}
                variants.append({
                    "variant_id": variant_id, "spec_path": spec.relative_to(root).as_posix(), "spec_sha256": hashlib.sha256(spec.read_bytes()).hexdigest(),
                    "check_path": check.relative_to(root).as_posix(), "check_sha256": hashlib.sha256(check.read_bytes()).hexdigest(),
                    "logical_tracks": {name: {"element_refs": refs} for name, refs in TRACKS.items()},
                    "transition_motion": {
                        "native_verification_status": "not_verified_native",
                    },
                    "draft_name": draft.name, "draft_path": str(draft), "draft_sha256": sha,
                    "gui_evidence_path": None, "gui_evidence_sha256": None, "status": "deferred",
                })
                if variant_id == "version_003":
                    results[variant_id] = HostReportedGuiEvidence({
                        "variant_id": variant_id, "app": profile["app"],
                        "transition_native_status": "not_verified_native",
                        "scope_constraints": ["transition_motion_excluded_from_native_gate"],
                        "draft": {"published_path": str(draft), "observed_path": str(staging / variant_id), "draft_id": draft.name, "published_sha256": sha},
                        "bindings": {"spec_path": spec.relative_to(root).as_posix(), "spec_sha256": hashlib.sha256(spec.read_bytes()).hexdigest(), "runtime_sha256": sha, "node_sha256": sha, "template_sha256": sha},
                        "steps": [{"name": name, "status": "passed"} for name in expected_steps], "snapshots": {}, "screenshots": screenshots,
                    })
            handoff = {
                "profile": profile, "variants": variants, "status": "deferred",
                "blocker": "computer_use_window_channel_unavailable",
                "verification": {"deterministic_status": "passed", "gui_sample_status": "deferred", "sample_variant_id": "version_003"},
            }
            (artifact / "handoff.json").write_text(json.dumps(handoff))

            def load_json(path, label):
                if label in {"CapCut GUI evidence schema", "CapCut handoff schema"}:
                    return {}
                return real_json_object(path, label)

            with mock.patch("tiktok_remix.editor_handoff._json_object", side_effect=load_json), \
                 mock.patch("tiktok_remix.editor_handoff.capcut_runtime_identity", return_value=profile["runtime"]), \
                 mock.patch("tiktok_remix.editor_handoff.capcut_template_sha256", return_value=sha), \
                 mock.patch("tiktok_remix.editor_handoff._validate_capcut_draft"), \
                 mock.patch("tiktok_remix.editor_handoff._capcut_snapshots_match", return_value=True):
                finalized = finalize_capcut_handoff(root, results)

            final_review = json.loads((root / "reviews" / "gate_06" / "preflight.json").read_text())
            self.assertEqual(finalized["verification"], {"deterministic_status": "passed", "gui_sample_status": "passed", "sample_variant_id": "version_003"})
            self.assertEqual(final_review["sample_variant_id"], "version_003")
            self.assertEqual(final_review["screenshots"], ["reviews/gate_06/screenshots/version_003_before.png", "reviews/gate_06/screenshots/version_003_after.png"])
            self.assertEqual(len(final_review["gui_evidence"]), 1)
            self.assertEqual(final_review["gui_evidence"][0]["variant_id"], "version_003")
            self.assertEqual(final_review["transition_native_status"], "not_verified_native")
            self.assertEqual(
                final_review["scope_constraints"],
                ["transition_motion_excluded_from_native_gate"],
            )

    def test_final_review_schema_allows_preparing_only_without_gui_evidence(self):
        from tiktok_remix.framework import schema_matches

        schema = json.loads((Path(__file__).parents[1] / "schemas" / "final-review.schema.json").read_text())
        preparing = {
            "version": "1.0", "gate_id": "gate_06", "status": "preparing",
            "handoff_sha256": "a" * 64, "checks": ["six_core_tracks"],
            "screenshots": [], "gui_evidence": [], "blocker": None,
            "transition_native_status": "not_verified_native",
            "scope_constraints": ["transition_motion_excluded_from_native_gate"],
        }
        self.assertTrue(schema_matches(preparing, schema))
        missing_scope = dict(preparing)
        missing_scope.pop("scope_constraints")
        self.assertFalse(schema_matches(missing_scope, schema))
        self.assertFalse(schema_matches(dict(preparing, status="awaiting_approval"), schema))
        self.assertFalse(schema_matches(dict(preparing, screenshots=["reviews/gate_06/fake.png"]), schema))

        deferred = dict(
            preparing, status="deferred", sample_variant_id="version_003", blocker=None,
            gui_error="gui_timeout", gui_error_ref=None,
        )
        self.assertTrue(schema_matches(deferred, schema))
        self.assertFalse(schema_matches(dict(deferred, sample_variant_id="version_999"), schema))
        self.assertFalse(schema_matches(dict(deferred, gui_error=None), schema))

        awaiting = dict(
            preparing, status="awaiting_approval", sample_variant_id="version_003", blocker=None,
            checks=["six_core_tracks", "caption_toggle", "dynamic_packaging_toggle", "save_close_reopen"],
            screenshots=[f"reviews/gate_06/screenshot_{index}.png" for index in range(2)],
            gui_evidence=[{"variant_id": "version_003", "path": "artifacts/08_capcut/gui_003.json", "sha256": "3" * 64}],
        )
        self.assertTrue(schema_matches(awaiting, schema))
        self.assertFalse(schema_matches(dict(awaiting, gui_evidence=[dict(awaiting["gui_evidence"][0], variant_id="version_002")]), schema))

    def test_handoff_schema_defers_gui_to_one_sample_after_deterministic_drafts(self):
        from tiktok_remix.framework import schema_matches

        schema = json.loads((Path(__file__).parents[1] / "schemas" / "capcut-handoff.schema.json").read_text())
        sha = "a" * 64
        tracks = {
            name: {"native_track_names": [name], "element_refs": refs, "flattened": False}
            for name, refs in TRACKS.items()
        }
        tracks["sfx"]["state"] = "placeholder_silence"
        handoff = {
            "schema_version": "1.0.0", "artifact_id": "capcut_handoff", "job_id": "job", "revision": 1,
            "generated_at": "2026-08-05T00:00:00Z",
            "produced_by": {"stage": "08_capcut_final", "module": "tiktok-smart-remixer", "version": "2.0.0"},
            "input_refs": [{"ref_type": "artifact", "ref_id": "packaging", "revision": 1}, {"ref_type": "artifact", "ref_id": "assets", "revision": 1}, {"ref_type": "template", "ref_id": "templates/capcut.json"}],
            "extensions": {}, "version": "1.0", "required_targets": ["capcut"],
            "source_integrity": {"current": 1, "total": 1},
            "sfx_placeholder": {"asset_id": "sfx_placeholder", "kind": "placeholder_silence", "file": "assets/silence.wav", "sha256": sha, "size_bytes": 45, "duration_us": 1, "volume": 0.0},
            "profile": {"version": "1.0", "required_targets": ["capcut"], "optional_tracks": [], "app": {"bundle_id": "com.lemon.lvoverseas", "version": "9.1.0"}, "template": {"path": "/template", "sha256": sha}, "runtime": {"requested_path": "/runtime", "resolved_path": "/runtime", "version": "0.15.0", "sha256": sha, "node_path": "/node", "node_resolved_path": "/node", "node_version": "v1.2.3", "node_sha256": sha}, "drafts_root": "/drafts", "draft_name_prefix": "job"},
            "variants": [{
                "variant_id": f"version_{index:03d}", "spec_path": f"specs/version_{index:03d}.json", "spec_sha256": sha,
                "check_path": f"specs/version_{index:03d}.check.json", "check_sha256": sha, "logical_tracks": tracks,
                "transition_motion": {
                    "track_id": "transition_motion", "packaging_state": "portable_verified",
                    "native_verification_status": "not_verified_native",
                    "catalog_id": "tiktok_transition_motion_v1", "catalog_sha256": sha,
                    "decisions": [{
                        "transition_id": f"version_{index:03d}:opening_001",
                        "anchor_id": "opening_001", "anchor_us": 0,
                        "preset_id": "opening.focus_reveal", "render_mode": "opening_reveal",
                        "state": "selected",
                    }],
                },
                "draft_name": f"job_{index:03d}", "draft_path": f"drafts/job_{index:03d}", "draft_sha256": sha,
                "gui_evidence_path": "gui/version_003.json" if index == 3 else None,
                "gui_evidence_sha256": sha if index == 3 else None, "status": "deferred",
            } for index in range(1, 6)],
            "verification": {"deterministic_status": "passed", "gui_sample_status": "passed", "sample_variant_id": "version_003"},
            "status": "awaiting_gate_06", "blocker": None,
        }

        self.assertTrue(schema_matches(handoff, schema))
        self.assertEqual(
            handoff["variants"][2]["transition_motion"]["native_verification_status"],
            "not_verified_native",
        )
        deferred_gui = json.loads(json.dumps(handoff))
        deferred_gui["status"] = "deferred"
        deferred_gui["verification"]["gui_sample_status"] = "deferred"
        for variant in deferred_gui["variants"]:
            variant["status"] = "deferred"
        deferred_gui["variants"][2]["gui_evidence_path"] = None
        deferred_gui["variants"][2]["gui_evidence_sha256"] = None
        self.assertTrue(schema_matches(deferred_gui, schema))

        deferred_as_passed = json.loads(json.dumps(handoff))
        deferred_as_passed["status"] = "deferred"
        self.assertFalse(schema_matches(deferred_as_passed, schema))

        blocked = json.loads(json.dumps(handoff))
        blocked["status"] = "blocked"
        blocked["verification"] = {
            "deterministic_status": "blocked", "gui_sample_status": "blocked", "sample_variant_id": "version_003",
        }
        self.assertTrue(schema_matches(blocked, schema))

        missing_sample_evidence = json.loads(json.dumps(handoff))
        missing_sample_evidence["variants"][2]["gui_evidence_path"] = None
        missing_sample_evidence["variants"][2]["gui_evidence_sha256"] = None
        self.assertFalse(schema_matches(missing_sample_evidence, schema))

        wrong_sample_evidence = json.loads(json.dumps(missing_sample_evidence))
        wrong_sample_evidence["variants"][1]["gui_evidence_path"] = "gui/version_002.json"
        wrong_sample_evidence["variants"][1]["gui_evidence_sha256"] = sha
        self.assertFalse(schema_matches(wrong_sample_evidence, schema))

        full_gui = json.loads(json.dumps(handoff))
        for variant in full_gui["variants"]:
            variant["gui_evidence_path"] = f"gui/{variant['variant_id']}.json"
            variant["gui_evidence_sha256"] = sha
            variant["status"] = "awaiting_gate_06"
        self.assertTrue(schema_matches(full_gui, schema))

        for index in range(5):
            with self.subTest(missing="draft_path", variant=index):
                invalid = json.loads(json.dumps(full_gui))
                invalid["variants"][index]["draft_path"] = None
                self.assertFalse(schema_matches(invalid, schema))
            with self.subTest(missing="draft_sha256", variant=index):
                invalid = json.loads(json.dumps(full_gui))
                invalid["variants"][index]["draft_sha256"] = None
                self.assertFalse(schema_matches(invalid, schema))

        unknown_sample = json.loads(json.dumps(handoff))
        unknown_sample["verification"]["sample_variant_id"] = "version_999"
        self.assertFalse(schema_matches(unknown_sample, schema))

        duplicate_variant = json.loads(json.dumps(handoff))
        duplicate_variant["variants"][4]["variant_id"] = "version_004"
        self.assertFalse(schema_matches(duplicate_variant, schema))

        non_formal_variant = json.loads(json.dumps(handoff))
        non_formal_variant["variants"][4]["variant_id"] = "version_006"
        self.assertFalse(schema_matches(non_formal_variant, schema))

    def test_prepare_handoff_rejects_duplicate_or_non_formal_variant_ids(self):
        from tiktok_remix.editor_handoff import prepare_capcut_handoff

        profile = {
            "runtime": {"requested_path": "/runtime", "node_path": "/node"},
            "template": {"path": "/template", "sha256": "a" * 64},
        }
        for variant_ids in (
            ["version_001", "version_002", "version_003", "version_004", "version_004"],
            ["version_001", "version_002", "version_003", "version_004", "version_006"],
        ):
            with self.subTest(variant_ids=variant_ids), tempfile.TemporaryDirectory() as temporary:
                def load(path, _):
                    if path.name == "packaging.json":
                        return {"variants": [{"variant_id": variant_id} for variant_id in variant_ids]}
                    if path.name == "asset_manifest.json":
                        return {"assets": []}
                    if path.name == "timings.json":
                        return {"duration_us": 1}
                    if path.name == "manifest.json":
                        return {"sources": []}
                    return profile

                with mock.patch("tiktok_remix.editor_handoff._json_object", side_effect=load), \
                     mock.patch("tiktok_remix.editor_handoff.capcut_runtime_identity", return_value=profile["runtime"]), \
                     mock.patch("tiktok_remix.editor_handoff.capcut_template_sha256", return_value="a" * 64):
                    with self.assertRaisesRegex(ValueError, "version_001 through version_005"):
                        prepare_capcut_handoff(Path(temporary))

    def test_recovery_moves_only_this_transaction_drafts_and_records_hashes(self):
        from tiktok_remix.editor_handoff import _recover_capcut_transaction

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            existing = root / "drafts" / "existing"; existing.mkdir(parents=True); (existing / "keep").write_text("keep")
            published = root / "drafts" / "new_001"; published.mkdir(); (published / "draft_info.json").write_text("new")
            staged = root / "staging" / "new_002"; staged.mkdir(parents=True); (staged / "draft_info.json").write_text("stage")

            manifest = _recover_capcut_transaction(root, "txn_12345678", [published], [staged], "toggle_failed")

            self.assertTrue(existing.is_dir())
            self.assertFalse(published.exists())
            self.assertFalse(staged.exists())
            self.assertEqual(manifest["status"], "recovered_failed")
            self.assertEqual(len(manifest["drafts"]), 2)
            self.assertTrue(all(len(item["sha256"]) == 64 for item in manifest["drafts"]))

    def test_partial_staging_created_before_compiler_error_is_recovered(self):
        from tiktok_remix.editor_handoff import _compile_transaction_draft, _recover_capcut_transaction

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            staging_root = root / "staging"; staging_root.mkdir()
            staged = staging_root / "planned_001"
            planned = []

            def partial_compile(*args, **kwargs):
                staged.mkdir()
                (staged / "partial.bin").write_bytes(b"partial")
                raise RuntimeError("compiler_failed_after_partial")

            with mock.patch("tiktok_remix.editor_handoff.compile_capcut_draft", side_effect=partial_compile):
                with self.assertRaisesRegex(RuntimeError, "compiler_failed_after_partial"):
                    _compile_transaction_draft(Path("spec.json"), staged, {}, staging_root, planned)

            self.assertEqual(planned, [staged])
            manifest = _recover_capcut_transaction(root, "txn_partial1", [], planned, "compiler_failed_after_partial")
            self.assertFalse(staged.exists())
            self.assertEqual(manifest["drafts"][0]["original_path"], str(staged))
            self.assertEqual(len(manifest["drafts"][0]["sha256"]), 64)
