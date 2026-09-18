import hashlib
import json
import shutil
import threading
import time
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tiktok_remix.packaging_contract import PORTABLE_CAPABILITIES
from tiktok_remix.remixer import (
    _bound_compatibility,
    _packaging_fingerprint,
    _run_one_packaging,
    _packaging_report,
    resume_stage,
    run_packaging,
    write_version_state,
)


def _registry():
    def target(profile_id, capabilities):
        return {
            "profile_id": profile_id,
            "app": {"name": "test", "version": "1.0"},
            "adapter": {"name": "test", "version": "1.0"},
            "template_sha256": "a" * 64,
            "environment": {"os": "test"},
            "capabilities": capabilities,
            "native_mappings": {},
            "evidence_hashes": {"evidence": "b" * 64},
            "verified_at": "2026-07-29T00:00:00Z",
        }

    return {
        "version": "1.0",
        "targets": {
            "hyperframes": target("hyperframes-0.1.2", {
                name: "preview_supported" for name in PORTABLE_CAPABILITIES
            }),
            "capcut": target("macos-capcut-9.1", {
                name: "verified_native" for name in PORTABLE_CAPABILITIES
            }),
            "jianying": target("windows-jianying-runtime-profile", {
                name: "verified_native" for name in PORTABLE_CAPABILITIES
            }),
        },
    }


def _write_bound_compatibility(version: Path, registry: dict) -> str:
    path = version / "compatibility.json"
    path.write_text(json.dumps(_bound_compatibility(
        version / "timeline.packaged.json", registry, {},
    )), encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


class PackagingWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.job = Path(self.temporary.name) / "job"
        self.run = self.job / "render" / "run_001"
        (self.job / "templates").mkdir(parents=True)
        (self.job / "templates" / "packaging.json").write_text(json.dumps({
            "version": "1.0", "template_id": "test", "operations": [],
        }), encoding="utf-8")
        (self.job / "templates" / "visual-style.json").write_text(json.dumps({
            "version": "1.0", "style_id": "test", "colors": {"text": "#FFFFFF"},
            "font_family": "Arial", "safe_area": {"top": 0, "right": 0, "bottom": 0, "left": 0},
        }), encoding="utf-8")
        (self.job / "product.md").write_text(
            "# Product\n\n## Facts\n- fact_001: Supported fact.\n",
            encoding="utf-8",
        )
        (self.job / "scripts").mkdir()
        (self.job / "scripts" / "script.json").write_text(json.dumps({
            "approved": True,
            "segments": [{
                "segment_id": "seg_001",
                "text": "Learn more",
                "highlight_text": "Learn more",
                "fact_refs": ["fact_001"],
            }],
        }), encoding="utf-8")
        self.registry = self.job / "registry.json"
        self.registry.write_text(json.dumps(_registry()), encoding="utf-8")
        versions = []
        for number in (1, 2):
            version = self.run / "versions" / f"version_{number:03d}"
            version.mkdir(parents=True)
            roughcut = version / "roughcut.mp4"
            roughcut.write_bytes(f"roughcut-{number}".encode())
            (version / "qc.json").write_text(json.dumps({
                "status": "accepted", "sha256": hashlib.sha256(roughcut.read_bytes()).hexdigest(),
            }), encoding="utf-8")
            (version / "timeline.roughcut.json").write_text(json.dumps({
                "version": "1.0", "video_id": version.name, "seed": number,
                "template_id": "test", "input_fingerprint": "input", "canvas": {"width": 1080, "height": 1920},
                "duration_us": 1_000_000, "tracks": [], "selection_signature": "[]", "similarity": 0,
            }), encoding="utf-8")
            write_version_state(version, {"status": "qc_passed", "input_fingerprint": "input"})
            versions.append({"video_id": version.name})
        (self.run / "batch_manifest.json").write_text(json.dumps({
            "requested_count": 2, "versions": versions, "input_fingerprint": "input",
        }), encoding="utf-8")

    def tearDown(self):
        self.temporary.cleanup()

    def test_resume_enters_packaging_after_accepted_roughcut(self):
        self.assertEqual(resume_stage(self.run / "versions" / "version_001", "input"), "packaging_plan")

    def test_blocked_registry_reports_each_version_before_profile_validation(self):
        blocked = _registry()
        for target in ("capcut", "jianying"):
            blocked["targets"][target]["capabilities"]["text.basic"] = "unsupported"
        self.registry.write_text(json.dumps(blocked), encoding="utf-8")
        (self.job / "templates" / "packaging.json").write_text(json.dumps({
            "version": "1.0",
            "template_id": "test",
            "operations": [{
                "operation_id": "cta_001",
                "capability": "text.basic",
                "kind": "text",
                "text": "Learn more",
                "start_us": 0,
                "end_us": 1_000_000,
                "style_preset": "cta.primary",
            }],
        }), encoding="utf-8")
        template = self.job / "invalid-capcut-template"
        template.mkdir()
        (template / "capcut-profile.json").write_text("{}", encoding="utf-8")
        jianying = self.job / "invalid-jianying.json"
        jianying.write_text("{}", encoding="utf-8")

        with mock.patch(
            "tiktok_remix.remixer.fingerprint_inputs", return_value="input",
        ), mock.patch(
            "tiktok_remix.remixer.run_capcut_packaging",
        ) as capcut, mock.patch(
            "tiktok_remix.remixer.run_jianying_packaging",
        ) as jianying_runner:
            report = run_packaging(
                self.run,
                self.registry,
                workers=1,
                capcut_template=template,
                jianying_profile=jianying,
            )

        self.assertEqual(report["packaging_blocked"], [
            "version_001", "version_002",
        ])
        self.assertEqual(report["status"], "needs_attention")
        capcut.assert_not_called()
        jianying_runner.assert_not_called()
        for version_id in ("version_001", "version_002"):
            version = self.run / "versions" / version_id
            state = json.loads((version / "status.json").read_text())
            compatibility = json.loads(
                (version / "compatibility.json").read_text(),
            )
            self.assertEqual(state["status"], "compatibility_blocked")
            self.assertEqual(
                state["compatibility_sha256"],
                hashlib.sha256(
                    (version / "compatibility.json").read_bytes(),
                ).hexdigest(),
            )
            self.assertEqual(
                set(compatibility["binding"]),
                {
                    "packaged_timeline_sha256",
                    "required_capabilities",
                    "registry_sha256",
                    "targets",
                },
            )
            self.assertEqual(
                compatibility["binding"]["required_capabilities"],
                ["text.basic"],
            )
            self.assertEqual(
                set(compatibility["binding"]["targets"]),
                {"hyperframes", "capcut", "jianying"},
            )

    def test_packaging_fingerprint_change_preserves_roughcut_and_invalidates_v2(self):
        version = self.run / "versions" / "version_001"
        (version / "timeline.packaged.json").write_text("{}", encoding="utf-8")
        write_version_state(version, {
            "status": "packaging_qc_passed", "input_fingerprint": "input",
            "packaging_input_fingerprint": "old",
        })
        before = hashlib.sha256((version / "roughcut.mp4").read_bytes()).hexdigest()

        self.assertEqual(resume_stage(version, "input", "new"), "packaging_plan")
        self.assertEqual(hashlib.sha256((version / "roughcut.mp4").read_bytes()).hexdigest(), before)

    def test_product_fact_mutation_changes_only_packaging_fingerprint(self):
        before = _packaging_fingerprint(
            self.job, self.registry, None, None,
        )
        roughcut = (
            self.run / "versions" / "version_001" / "roughcut.mp4"
        )
        roughcut_before = roughcut.read_bytes()

        (self.job / "product.md").write_text(
            "# Product\n\n## Facts\n- fact_001: Mutated fact.\n",
            encoding="utf-8",
        )

        self.assertNotEqual(
            _packaging_fingerprint(self.job, self.registry, None, None),
            before,
        )
        self.assertEqual(roughcut.read_bytes(), roughcut_before)

    def test_resume_requires_state_bound_packaged_timeline_hash(self):
        version = self.run / "versions" / "version_001"
        (version / "timeline.packaged.json").write_text(json.dumps({
            "parent_timeline_sha256": hashlib.sha256(
                (version / "timeline.roughcut.json").read_bytes()
            ).hexdigest(),
        }), encoding="utf-8")
        write_version_state(version, {
            "status": "hyperframes_preview_passed", "input_fingerprint": "input",
            "packaging_input_fingerprint": "package",
        })

        self.assertEqual(resume_stage(version, "input", "package"), "packaging_plan")

    def test_resume_rechecks_forged_compatibility_even_with_matching_state_hash(self):
        version = self.run / "versions" / "version_001"
        packaged = version / "timeline.packaged.json"
        packaged.write_text(json.dumps({
            "parent_timeline_sha256": hashlib.sha256(
                (version / "timeline.roughcut.json").read_bytes()
            ).hexdigest(),
            "required_capabilities": [],
        }), encoding="utf-8")
        _write_bound_compatibility(version, _registry())
        compatibility_path = version / "compatibility.json"
        forged = json.loads(compatibility_path.read_text())
        forged["binding"]["registry_sha256"] = "f" * 64
        compatibility_path.write_text(json.dumps(forged), encoding="utf-8")
        write_version_state(version, {
            "status": "compatibility_passed",
            "input_fingerprint": "input",
            "packaging_input_fingerprint": "package",
            "packaged_timeline_sha256": hashlib.sha256(
                packaged.read_bytes(),
            ).hexdigest(),
            "compatibility_sha256": hashlib.sha256(
                compatibility_path.read_bytes(),
            ).hexdigest(),
        })

        with mock.patch(
            "tiktok_remix.remixer.packaging_profile_bindings",
            return_value={},
        ):
            self.assertEqual(
                resume_stage(
                    version,
                    "input",
                    "package",
                    registry=_registry(),
                    job_dir=self.job,
                ),
                "compatibility",
            )

    def test_adapter_failure_is_isolated_and_untrusted_other_result_stays_pending(self):
        def hyperframes(output):
            evidence = json.loads((output / "verification.json").read_text())
            evidence.update({
                "status": "verified",
                "commands": [
                    {"argv": ["npx", "hyperframes", "lint"], "returncode": 0},
                    {"argv": ["npx", "hyperframes", "validate"], "returncode": 0},
                    {"argv": ["npx", "hyperframes", "inspect"], "returncode": 0},
                ],
            })
            (output / "verification.json").write_text(json.dumps(evidence), encoding="utf-8")
            return evidence

        def capcut(version, *_):
            if version.name == "version_001":
                raise RuntimeError("capcut failed")
            output = version / "capcut"
            output.mkdir()
            spec = output / "packaging-spec.json"
            spec.write_text("{}", encoding="utf-8")
            draft = output / "draft"
            draft.write_bytes(b"draft")
            evidence = {
                "status": "verified", "profile_id": "macos-capcut-9.1",
                "template_sha256": "a" * 64, "spec_sha256": hashlib.sha256(spec.read_bytes()).hexdigest(),
                "draft_path": str(draft), "draft_sha256": hashlib.sha256(draft.read_bytes()).hexdigest(),
                "evidence_sha256": "b" * 64,
            }
            (output / "native_evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
            return {"status": "verified"}

        def jianying(version, *_):
            output = version / "jianying"
            output.mkdir()
            manifest = {"manifest_sha256": "a" * 64}
            (output / "packaging-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            (output / "native_evidence.json").write_text(json.dumps({
                "status": "verified", "snapshot": {"manifest_sha256": "a" * 64},
            }), encoding="utf-8")
            return {"status": "verified"}

        with mock.patch("tiktok_remix.remixer.fingerprint_inputs", return_value="input"), mock.patch(
            "tiktok_remix.remixer.validate_packaging_profiles", return_value=_registry(),
        ), mock.patch(
            "tiktok_remix.remixer.packaging_profile_bindings", return_value={},
        ), mock.patch(
            "tiktok_remix.remixer.verify_hyperframes_project", side_effect=hyperframes,
        ), mock.patch(
            "tiktok_remix.remixer.run_capcut_packaging",
            side_effect=capcut,
        ), mock.patch(
            "tiktok_remix.remixer.run_jianying_packaging",
            side_effect=jianying,
        ):
            report = run_packaging(self.run, self.registry, workers=1)

        self.assertEqual(report["failed"], ["version_001"])
        self.assertEqual(report["completed"], [])
        self.assertEqual(report["pending"], ["version_002"])
        self.assertEqual(json.loads((self.run / "versions" / "version_002" / "packaging_qc.json").read_text())["status"], "accepted")

    def test_stale_qc_cannot_complete_a_failed_or_unbound_version(self):
        version = self.run / "versions" / "version_001"
        (version / "timeline.packaged.json").write_text(json.dumps({
            "parent_timeline_sha256": hashlib.sha256(
                (version / "timeline.roughcut.json").read_bytes()
            ).hexdigest(),
        }), encoding="utf-8")
        write_version_state(version, {
            "status": "failed", "input_fingerprint": "input",
            "packaging_input_fingerprint": "package", "packaged_timeline_sha256": "a" * 64,
        })
        (version / "packaging_qc.json").write_text(json.dumps({"status": "accepted"}), encoding="utf-8")

        report = _packaging_report(self.run, "input")

        self.assertEqual(report["completed"], [])
        self.assertEqual(report["failed"], ["version_001"])

    def test_symlinked_version_is_never_dispatched_or_written(self):
        version = self.run / "versions" / "version_002"
        outside = Path(self.temporary.name) / "outside"
        outside.mkdir()
        shutil.rmtree(version)
        version.symlink_to(outside, target_is_directory=True)
        with mock.patch("tiktok_remix.remixer.fingerprint_inputs", return_value="input"), mock.patch(
            "tiktok_remix.remixer.validate_packaging_profiles", return_value=_registry(),
        ), mock.patch(
            "tiktok_remix.remixer.packaging_profile_bindings", return_value={},
        ), mock.patch(
            "tiktok_remix.remixer._run_one_packaging",
        ) as package:
            report = run_packaging(self.run, self.registry, workers=1)

        self.assertEqual(package.call_count, 1)
        self.assertIn("version_002", report["pending"])
        self.assertFalse((outside / "status.json").exists())

    def test_workers_bound_real_packaging_dispatch(self):
        active = 0
        maximum = 0
        lock = threading.Lock()

        def package(*_):
            nonlocal active, maximum
            with lock:
                active += 1
                maximum = max(maximum, active)
            time.sleep(0.02)
            with lock:
                active -= 1

        with mock.patch("tiktok_remix.remixer.fingerprint_inputs", return_value="input"), mock.patch(
            "tiktok_remix.remixer.validate_packaging_profiles", return_value=_registry(),
        ), mock.patch(
            "tiktok_remix.remixer.packaging_profile_bindings", return_value={},
        ), mock.patch(
            "tiktok_remix.remixer._run_one_packaging", side_effect=package,
        ):
            run_packaging(self.run, self.registry, workers=2)

        self.assertEqual(maximum, 2)

    def test_qc_publish_failure_does_not_advance_state(self):
        version = self.run / "versions" / "version_001"
        packaged = version / "timeline.packaged.json"
        packaged.write_text("{}", encoding="utf-8")
        for target in ("capcut", "jianying"):
            evidence = version / target / "native_evidence.json"
            evidence.parent.mkdir()
            evidence.write_text("{}", encoding="utf-8")
        write_version_state(version, {
            "status": "jianying_native_verified", "input_fingerprint": "input",
            "packaging_input_fingerprint": "package",
            "packaged_timeline_sha256": hashlib.sha256(packaged.read_bytes()).hexdigest(),
            "capcut_evidence_sha256": hashlib.sha256((version / "capcut" / "native_evidence.json").read_bytes()).hexdigest(),
            "jianying_evidence_sha256": hashlib.sha256((version / "jianying" / "native_evidence.json").read_bytes()).hexdigest(),
        })
        with mock.patch("tiktok_remix.remixer.resume_stage", return_value="packaging_qc"), mock.patch(
            "tiktok_remix.remixer._write_json", side_effect=OSError("full"),
        ):
            with self.assertRaisesRegex(OSError, "full"):
                _run_one_packaging(version, self.job, "input", "package", _registry(), None, None)

        self.assertEqual(json.loads((version / "status.json").read_text())["status"], "jianying_native_verified")

    def test_failed_packaging_qc_restarts_at_earliest_missing_capcut_evidence(self):
        version = self.run / "versions" / "version_001"
        packaged = version / "timeline.packaged.json"
        packaged.write_text(json.dumps({
            "parent_timeline_sha256": hashlib.sha256(
                (version / "timeline.roughcut.json").read_bytes()
            ).hexdigest(),
            "required_capabilities": [],
        }), encoding="utf-8")
        compatibility_sha256 = _write_bound_compatibility(
            version, _registry(),
        )
        draft = version / "capcut" / "draft"
        draft.parent.mkdir()
        draft.write_bytes(b"draft")
        write_version_state(version, {
            "status": "failed", "failed_stage": "packaging_qc", "input_fingerprint": "input",
            "packaging_input_fingerprint": "package",
            "packaged_timeline_sha256": hashlib.sha256(packaged.read_bytes()).hexdigest(),
            "compatibility_sha256": compatibility_sha256,
        })
        draft.unlink()

        with mock.patch("tiktok_remix.remixer.packaging_profile_bindings", return_value={}), mock.patch(
            "tiktok_remix.remixer.hyperframes_evidence_is_fresh", return_value=True,
        ), mock.patch(
            "tiktok_remix.remixer.capcut_native_evidence_matches", side_effect=lambda *_: draft.is_file(),
        ):
            self.assertEqual(
                resume_stage(version, "input", "package", registry=_registry(), job_dir=self.job),
                "capcut",
            )

    def test_failed_packaging_qc_restarts_at_hyperframes_when_preview_asset_changes(self):
        version = self.run / "versions" / "version_001"
        packaged = version / "timeline.packaged.json"
        packaged.write_text(json.dumps({
            "parent_timeline_sha256": hashlib.sha256(
                (version / "timeline.roughcut.json").read_bytes()
            ).hexdigest(),
            "required_capabilities": [],
        }), encoding="utf-8")
        compatibility_sha256 = _write_bound_compatibility(
            version, _registry(),
        )
        write_version_state(version, {
            "status": "failed", "failed_stage": "packaging_qc", "input_fingerprint": "input",
            "packaging_input_fingerprint": "package",
            "packaged_timeline_sha256": hashlib.sha256(packaged.read_bytes()).hexdigest(),
            "compatibility_sha256": compatibility_sha256,
        })

        with mock.patch("tiktok_remix.remixer.hyperframes_evidence_is_fresh", return_value=False):
            self.assertEqual(resume_stage(version, "input", "package"), "hyperframes")

    def test_versions_root_symlink_is_not_dispatched_or_written(self):
        outside = Path(self.temporary.name) / "outside-versions"
        outside.mkdir()
        for version_id in ("version_001", "version_002"):
            external = outside / version_id
            external.mkdir()
            (external / "status.json").write_text("external", encoding="utf-8")
        shutil.rmtree(self.run / "versions")
        (self.run / "versions").symlink_to(outside, target_is_directory=True)
        with mock.patch("tiktok_remix.remixer.fingerprint_inputs", return_value="input"), mock.patch(
            "tiktok_remix.remixer.validate_packaging_profiles", return_value=_registry(),
        ), mock.patch("tiktok_remix.remixer._run_one_packaging") as package:
            report = run_packaging(self.run, self.registry, workers=1)

        self.assertEqual(package.call_count, 0)
        self.assertEqual(report["pending"], ["version_001", "version_002"])
        self.assertEqual(
            [(outside / name / "status.json").read_text(encoding="utf-8")
             for name in ("version_001", "version_002")],
            ["external", "external"],
        )

    def test_precreated_native_evidence_never_completes_or_skips_native_gate(self):
        version = self.run / "versions" / "version_001"
        packaged = version / "timeline.packaged.json"
        packaged.write_text(json.dumps({
            "parent_timeline_sha256": hashlib.sha256(
                (version / "timeline.roughcut.json").read_bytes()
            ).hexdigest(),
            "required_capabilities": [],
        }), encoding="utf-8")
        compatibility_sha256 = _write_bound_compatibility(
            version, _registry(),
        )
        capcut = version / "capcut" / "native_evidence.json"
        jianying = version / "jianying" / "native_evidence.json"
        capcut.parent.mkdir()
        jianying.parent.mkdir()
        capcut.write_text("{}", encoding="utf-8")
        jianying.write_text("{}", encoding="utf-8")
        state = {
            "status": "packaging_qc_passed", "input_fingerprint": "input",
            "packaging_input_fingerprint": "package",
            "packaged_timeline_sha256": hashlib.sha256(packaged.read_bytes()).hexdigest(),
            "compatibility_sha256": compatibility_sha256,
            "capcut_evidence_sha256": hashlib.sha256(capcut.read_bytes()).hexdigest(),
            "jianying_evidence_sha256": hashlib.sha256(jianying.read_bytes()).hexdigest(),
        }
        write_version_state(version, state)
        (version / "packaging_qc.json").write_text(json.dumps({
            "status": "accepted", "input_fingerprint": "input",
            "packaging_input_fingerprint": "package",
            "packaged_timeline_sha256": state["packaged_timeline_sha256"],
            "capcut_evidence_sha256": state["capcut_evidence_sha256"],
            "jianying_evidence_sha256": state["jianying_evidence_sha256"],
        }), encoding="utf-8")

        report = _packaging_report(self.run, "input")

        self.assertEqual(report["capcut_verified"], [])
        self.assertEqual(report["jianying_verified"], [])
        self.assertEqual(report["completed"], [])

        with mock.patch("tiktok_remix.remixer.packaging_profile_bindings", return_value={}), mock.patch(
            "tiktok_remix.remixer.hyperframes_evidence_is_fresh", return_value=True,
        ):
            self.assertEqual(
                resume_stage(version, "input", "package", registry=_registry(), job_dir=self.job),
                "capcut",
            )

    def test_failed_packaging_plan_stops_before_later_missing_compatibility(self):
        version = self.run / "versions" / "version_001"
        packaged = version / "timeline.packaged.json"
        packaged.write_text(json.dumps({
            "parent_timeline_sha256": hashlib.sha256(
                (version / "timeline.roughcut.json").read_bytes()
            ).hexdigest(),
        }), encoding="utf-8")
        write_version_state(version, {
            "status": "failed", "failed_stage": "packaging_plan",
            "input_fingerprint": "input", "packaging_input_fingerprint": "package",
            "packaged_timeline_sha256": hashlib.sha256(packaged.read_bytes()).hexdigest(),
        })

        self.assertEqual(resume_stage(version, "input", "package"), "packaging_plan")

    def test_failed_capcut_returns_earlier_stale_hyperframes_stage(self):
        version = self.run / "versions" / "version_001"
        packaged = version / "timeline.packaged.json"
        packaged.write_text(json.dumps({
            "parent_timeline_sha256": hashlib.sha256(
                (version / "timeline.roughcut.json").read_bytes()
            ).hexdigest(),
            "required_capabilities": [],
        }), encoding="utf-8")
        compatibility_sha256 = _write_bound_compatibility(
            version, _registry(),
        )
        write_version_state(version, {
            "status": "failed", "failed_stage": "capcut", "input_fingerprint": "input",
            "packaging_input_fingerprint": "package",
            "packaged_timeline_sha256": hashlib.sha256(packaged.read_bytes()).hexdigest(),
            "compatibility_sha256": compatibility_sha256,
        })

        with mock.patch("tiktok_remix.remixer.hyperframes_evidence_is_fresh", return_value=False):
            self.assertEqual(resume_stage(version, "input", "package"), "hyperframes")

    def test_failed_packaging_qc_with_fresh_prior_evidence_returns_qc(self):
        version = self.run / "versions" / "version_001"
        packaged = version / "timeline.packaged.json"
        packaged.write_text(json.dumps({
            "parent_timeline_sha256": hashlib.sha256(
                (version / "timeline.roughcut.json").read_bytes()
            ).hexdigest(),
            "required_capabilities": [],
        }), encoding="utf-8")
        compatibility_sha256 = _write_bound_compatibility(
            version, _registry(),
        )
        write_version_state(version, {
            "status": "failed", "failed_stage": "packaging_qc", "input_fingerprint": "input",
            "packaging_input_fingerprint": "package",
            "packaged_timeline_sha256": hashlib.sha256(packaged.read_bytes()).hexdigest(),
            "compatibility_sha256": compatibility_sha256,
        })

        with mock.patch("tiktok_remix.remixer.packaging_profile_bindings", return_value={}), mock.patch(
            "tiktok_remix.remixer.hyperframes_evidence_is_fresh", return_value=True,
        ), mock.patch(
            "tiktok_remix.remixer.capcut_native_evidence_matches", return_value=True,
        ), mock.patch("tiktok_remix.remixer.jianying_native_evidence_matches", return_value=True):
            self.assertEqual(
                resume_stage(version, "input", "package", registry=_registry(), job_dir=self.job),
                "packaging_qc",
            )


if __name__ == "__main__":
    unittest.main()
