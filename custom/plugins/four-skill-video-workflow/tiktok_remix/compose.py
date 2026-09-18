"""Stage 7 FFmpeg anchor-cut composition and evidence publication."""

import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from .framework import (
    job_file,
    legacy_word_timings_allowed,
    load_job,
    regular_file,
    schema_matches,
    sha256_path,
    utc_now,
    verified_manifest_file,
)
from .io import atomic_write_json
from .caption_motion import build_caption_groups, check_caption_safety
from .hyperframes_adapter import (
    build_hyperframes_project,
    verify_formal_packaging,
    verify_hyperframes_project,
)
from .packaging import anchor_packaging_plan
from .render import (
    inspect_loudness,
    inspect_media,
    mix_audio,
    publish_preview,
    render_anchor_cut,
    render_sfx_stem,
)
from .sfx_packaging import SFX_CATALOG_PATH, load_sfx_catalog, sfx_decisions_sha256


ROOT = Path(__file__).parents[1]


def _read(path: Path, label: str) -> dict:
    try:
        value = json.loads(regular_file(path, label).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid {label}") from error
    if not isinstance(value, dict):
        raise ValueError(f"invalid {label}")
    return value


def _schema(name: str) -> dict:
    return _read(ROOT / "schemas" / name, name)


def _schema_bound(payload: dict, name: str) -> None:
    if not schema_matches(payload, _schema(name)):
        raise ValueError(f"schema validation failed: {name}")


def _asset(job_dir: Path, manifest: dict, kind: str, *, required: bool) -> Path:
    matches = [item for item in manifest["assets"] if item.get("kind") == kind]
    if not matches and not required:
        return None
    if len(matches) != 1:
        raise ValueError(f"compose requires exactly one {kind} asset")
    item = matches[0]
    path = regular_file(job_file(job_dir, item["file"]), kind)
    if path.stat().st_size != item.get("size_bytes") or sha256_path(path) != item.get("sha256"):
        raise ValueError(f"{kind} integrity mismatch")
    if kind == "music" and (item.get("licensed") is not True or item.get("instrumental") is not True):
        raise ValueError("music must be licensed and instrumental")
    return path


def _timeline_qa(timeline: dict) -> None:
    video = [segment for track in timeline["tracks"] if track["type"] == "video" for segment in track["segments"]]
    video.sort(key=lambda item: item["timeline_range"]["start_us"])
    end = 0
    for segment in video:
        if segment["timeline_range"]["start_us"] != end:
            raise ValueError("video timeline must be continuous")
        end = segment["timeline_range"]["end_us"]
    if not video or end != timeline["duration_us"]:
        raise ValueError("video timeline must cover duration_us")


def _mux(anchor: Path, mixed: Path, output: Path) -> None:
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(anchor), "-i", str(mixed),
        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "copy",
        "-movflags", "+faststart", str(output),
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as error:
        raise RuntimeError(error.stderr.strip() or "ffmpeg mux failed") from error


def _revision(path: Path) -> int:
    try:
        previous = _read(path, path.name).get("revision", 0)
    except ValueError:
        previous = 0
    return previous + 1 if isinstance(previous, int) else 1


def _publish_batch(pairs: list[tuple[Path | None, Path]], backup_root: Path) -> None:
    """Replace a verified batch and roll back every prior replacement on error."""
    published = []
    backup_root.mkdir(parents=True)
    try:
        for index, (source, destination) in enumerate(pairs):
            if destination.is_symlink() or (source is not None and not source.exists()):
                raise ValueError("invalid compose batch target")
            destination.parent.mkdir(parents=True, exist_ok=True)
            backup = backup_root / str(index)
            if destination.exists():
                destination.replace(backup)
            if source is None:
                published.append((source, destination, backup))
                continue
            try:
                source.replace(destination)
            except Exception:
                if backup.exists():
                    backup.replace(destination)
                raise
            published.append((source, destination, backup))
    except Exception:
        for source, destination, backup in reversed(published):
            if source is not None and destination.exists():
                source.parent.mkdir(parents=True, exist_ok=True)
                destination.replace(source)
            if backup.exists():
                backup.replace(destination)
        raise


def _stage_copy(job_dir: Path, stage_dir: Path, relative: str) -> Path:
    source = job_file(job_dir, relative)
    destination = stage_dir.joinpath(*relative.split("/"))
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    return destination


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, allow_nan=False,
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _extract_transition_frame(preview: Path, output: Path, at_us: int) -> str:
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-ss", f"{at_us / 1_000_000:.6f}", "-i", str(preview),
        "-frames:v", "1", str(output),
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, text=True)
        frame = regular_file(output, "transition review frame")
        if frame.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("invalid PNG")
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise RuntimeError("transition review frame extraction failed") from error
    return sha256_path(frame)


def _transition_review_evidence(
    stage_dir: Path, variant_id: str, preview: Path, decisions: list[dict],
    observations: dict, *, fps: int, duration_us: int,
) -> tuple[dict, dict[str, str]]:
    selected = [item for item in decisions if item["variant_id"] == variant_id]
    observation_by_anchor = {
        item["anchor_id"]: item for item in observations["observations"]
        if item["variant_id"] == variant_id
    }
    frame_us = max(1, 1_000_000 // fps)
    maximum_us = max(0, duration_us - frame_us)
    frame_outputs = {}
    items = []
    for decision in selected:
        transition_id = decision["transition_id"]
        if any(not (character.isalnum() or character in "._-:") for character in transition_id):
            raise ValueError("invalid transition review identity")
        observation = observation_by_anchor.get(decision["anchor_id"])
        if not isinstance(observation, dict):
            raise ValueError("transition review observation mismatch")
        frames = []
        if decision["render_mode"] != "hard_cut":
            times = {
                "start": decision["start_us"],
                "peak": (decision["start_us"] + decision["end_us"]) // 2,
                "end": decision["end_us"] - frame_us,
            }
            frames = {}
            for role, at_us in times.items():
                at_us = max(0, min(maximum_us, at_us))
                relative = (
                    f"reviews/gate_05/transitions/{variant_id}/"
                    f"{transition_id}-{role}.png"
                )
                digest = _extract_transition_frame(preview, stage_dir / relative, at_us)
                frames[role] = {"path": relative, "sha256": digest}
                frame_outputs[relative] = digest
        items.append({
            **{key: decision[key] for key in (
                "transition_id", "anchor_id", "preset_id", "state", "reason",
                "score", "seed", "safety", "sfx_cue",
            )},
            "handles": observation["handles"], "frames": frames,
        })
    return {
        "status": "awaiting_content_review",
        "decision_sha256": _canonical_sha256(selected),
        "items": items,
    }, frame_outputs


def _current_sfx_evidence(job_dir: Path, packaging: dict) -> dict:
    root = Path(job_dir).resolve()
    catalog = load_sfx_catalog()
    sfx = packaging.get("sfx_packaging")
    if (
        not isinstance(sfx, dict)
        or sfx.get("catalog_sha256") != sha256_path(SFX_CATALOG_PATH)
        or sfx.get("catalog_id") != catalog["catalog_id"]
    ):
        raise ValueError("SFX render evidence catalog mismatch")
    selected_variant_id = packaging.get("selected_variant_id")
    variant = next((
        item for item in packaging.get("variants", [])
        if isinstance(item, dict) and item.get("variant_id") == selected_variant_id
    ), None)
    if variant is None:
        raise ValueError("SFX render evidence variant mismatch")
    timeline = regular_file(job_file(root, variant["timeline_path"]), "SFX evidence timeline")
    if sha256_path(timeline) != variant["timeline_sha256"]:
        raise ValueError("SFX render evidence timeline mismatch")
    manifest = _read(
        job_file(root, "artifacts/05_assets_audio/asset_manifest.json"),
        "asset_manifest.json",
    )
    voice = _asset(root, manifest, "voice", required=True)
    music = _asset(root, manifest, "music", required=False)
    baseline = regular_file(
        job_file(root, f"renders/variants/{selected_variant_id}/preview.mp4"),
        "SFX baseline preview",
    )
    selected_events = [
        item for item in sfx.get("decisions", [])
        if isinstance(item, dict) and item.get("variant_id") == selected_variant_id
        and item.get("state") == "selected"
    ]
    status, stem_sha256, sfx_preview_sha256 = "no_selected_events", None, None
    if selected_events:
        stem = regular_file(
            job_file(root, f"renders/variants/{selected_variant_id}/sfx-stem.wav"),
            "SFX stem",
        )
        sfx_preview = regular_file(
            job_file(root, f"renders/variants/{selected_variant_id}/sfx-preview.mp4"),
            "SFX preview",
        )
        status = "awaiting_content_review"
        stem_sha256, sfx_preview_sha256 = sha256_path(stem), sha256_path(sfx_preview)
    return {
        "status": status, "selected_variant_id": selected_variant_id,
        "catalog_sha256": sfx["catalog_sha256"],
        "decisions_sha256": sfx_decisions_sha256(sfx["decisions"]),
        "timeline_sha256": sha256_path(timeline), "voice_sha256": sha256_path(voice),
        "music_sha256": sha256_path(music) if music is not None else None,
        "baseline_preview_sha256": sha256_path(baseline),
        "selected_event_count": len(selected_events),
        "stem_sha256": stem_sha256, "sfx_preview_sha256": sfx_preview_sha256,
    }


def verify_sfx_render_evidence(job_dir: Path, packaging: dict, report: dict) -> dict:
    try:
        expected = _current_sfx_evidence(job_dir, packaging)
        if report.get("sfx_evidence") != expected:
            raise ValueError
        selected_id = expected["selected_variant_id"]
        variants = report["variants"]
        selected = next(item for item in variants if item.get("variant_id") == selected_id)
        if selected.get("preview", {}).get("sha256") != expected["baseline_preview_sha256"]:
            raise ValueError
        if expected["selected_event_count"]:
            if (
                selected.get("sfx_stem", {}).get("sha256") != expected["stem_sha256"]
                or selected.get("sfx_preview", {}).get("sha256") != expected["sfx_preview_sha256"]
            ):
                raise ValueError
        elif "sfx_stem" in selected or "sfx_preview" in selected:
            raise ValueError
        if any(
            item.get("variant_id") != selected_id
            and ("sfx_stem" in item or "sfx_preview" in item)
            for item in variants
        ):
            raise ValueError
    except (KeyError, TypeError, StopIteration, ValueError):
        raise ValueError("SFX render evidence mismatch") from None
    return expected


def run_compose_stage(job_dir: Path) -> dict:
    """Render all Stage 6 variants, then publish strict Stage 7 evidence for Gate 5."""
    job_dir = Path(job_dir).resolve()
    job = load_job(job_dir)
    batch_path = job_file(job_dir, "artifacts/06_edit/batch_manifest.json")
    batch = _read(batch_path, "batch_manifest.json")
    _schema_bound(batch, "remix-batch.schema.json")
    edit_path = job_file(job_dir, batch["edit_decisions"]["path"])
    if sha256_path(edit_path) != batch["edit_decisions"]["sha256"]:
        raise ValueError("edit decisions integrity mismatch")
    edit = _read(edit_path, "edit_decisions.json")
    if not isinstance(edit.get("revision"), int) or edit["revision"] < 1:
        raise ValueError("invalid edit decisions revision")
    audio_plan = _read(job_file(job_dir, "artifacts/05_assets_audio/audio_plan.json"), "audio_plan.json")
    asset_manifest = _read(job_file(job_dir, "artifacts/05_assets_audio/asset_manifest.json"), "asset_manifest.json")
    _schema_bound(audio_plan, "audio-plan.schema.json")
    _schema_bound(asset_manifest, "asset-manifest.schema.json")
    manifest = _read(job_file(job_dir, "inputs/manifest.json"), "manifest.json")
    for source in manifest.get("sources", []):
        verified_manifest_file(source, f"source {source.get('source_id')}")
    voice = _asset(job_dir, asset_manifest, "voice", required=True)
    word_timings_path = _asset(job_dir, asset_manifest, "word_timings", required=False)
    if word_timings_path is None:
        if not legacy_word_timings_allowed(job_dir):
            raise ValueError("Audio Plan 1.1 requires word timings manifest asset")
        word_timings_path = regular_file(
            job_file(job_dir, "artifacts/05_assets_audio/word_timings.json"),
            "word_timings",
        )
    music = _asset(job_dir, asset_manifest, "music", required=False)

    revision = _revision(job_file(job_dir, "artifacts/07_compose/packaging.json"))
    packaging = anchor_packaging_plan(job_dir, job, batch, asset_manifest, revision, edit["revision"])
    _schema_bound(packaging, "packaging.schema.json")
    sfx_catalog = load_sfx_catalog()
    sfx_assets = {
        item["asset_id"]: SFX_CATALOG_PATH.parent / item["file"]
        for item in sfx_catalog["assets"]
    }
    timings = _read(job_file(job_dir, "artifacts/05_assets_audio/timings.json"), "timings.json")
    word_timings = _read(word_timings_path, "word_timings.json")
    script_relative = "artifacts/03_script/script.json" if (job_dir / "artifacts/03_script/script.json").is_file() else "scripts/script.json"
    script = _read(job_file(job_dir, script_relative), "script.json")
    timed_segments = [
        {**timing, "role": script_segment.get("role")}
        for timing, script_segment in zip(timings["segments"], script["segments"])
    ]
    style = _read(job_file(job_dir, "templates/visual-style.json"), "visual-style.json")
    safe_area = style.get("parameters", style)["safe_area"]
    assignments = {
        item["variant_id"]: item for item in packaging["caption_motion"]["assignments"]
    }
    occupied_by_variant = job.get("extensions", {}).get("caption_occupied_regions", {})
    if (
        not isinstance(occupied_by_variant, dict)
        or not set(occupied_by_variant) <= set(assignments)
        or not all(isinstance(value, list) for value in occupied_by_variant.values())
    ):
        raise ValueError("invalid caption occupied regions")
    runtime_value = job["runtimes"].get("hyperframes")
    runtime = Path(runtime_value) if isinstance(runtime_value, str) else Path()
    if not runtime.is_absolute() or not runtime.is_file():
        raise ValueError("formal HyperFrames runtime is unavailable")
    stage_context = tempfile.TemporaryDirectory(prefix=".compose-batch-", dir=job_dir)
    stage_dir = Path(stage_context.name)
    artifact_dir = stage_dir / "artifacts/07_compose"
    schema_dir = artifact_dir / "schemas"
    schema_dir.mkdir(parents=True, exist_ok=True)
    for name in (
        "packaging.schema.json", "render-report.schema.json",
        "hyperframes-verification.schema.json", "dynamic-packaging-observations.schema.json",
        "transition-observations.schema.json",
    ):
        atomic_write_json(schema_dir / name, _schema(name))
    packaging_path = artifact_dir / "packaging.json"
    atomic_write_json(packaging_path, packaging)
    _stage_copy(job_dir, stage_dir, "job.json")
    _stage_copy(job_dir, stage_dir, "artifacts/06_edit/batch_manifest.json")
    _stage_copy(job_dir, stage_dir, "artifacts/06_edit/edit_decisions.json")
    _stage_copy(job_dir, stage_dir, job["templates"]["packaging"])
    for relative in (
        "artifacts/03_script/script.json",
        "artifacts/03_script/fact_ledger.json",
        "artifacts/04_scene_plan/scene_plan.json",
        "artifacts/04_scene_plan/variant_scene_plans.json",
        "artifacts/04_scene_plan/creative_intent.json",
    ):
        _stage_copy(job_dir, stage_dir, relative)
    observations_relative = packaging["dynamic_packaging"]["observations_path"]
    observations = _read(job_file(job_dir, observations_relative), "dynamic packaging observations")
    _stage_copy(job_dir, stage_dir, observations_relative)
    for observation in observations["observations"]:
        for frame in observation["evidence_frames"]:
            _stage_copy(job_dir, stage_dir, frame["path"])
        if "mask_path" in observation:
            _stage_copy(job_dir, stage_dir, observation["mask_path"])
    transition_relative = packaging["transition_motion"]["observations_path"]
    try:
        staged_transition = _stage_copy(job_dir, stage_dir, transition_relative)
        transition_observations = _read(
            staged_transition, "transition observations",
        )
        _schema_bound(transition_observations, "transition-observations.schema.json")
        if sha256_path(staged_transition) != packaging["transition_motion"]["observations_sha256"]:
            raise ValueError("transition observations integrity mismatch")
        transition_frames = {}
        for observation in transition_observations["observations"]:
            for frame in observation["evidence_frames"]:
                relative = frame["path"]
                if relative in transition_frames:
                    if transition_frames[relative] != frame["sha256"]:
                        raise ValueError("transition observation frame hash mismatch")
                    continue
                staged_frame = _stage_copy(job_dir, stage_dir, relative)
                digest = sha256_path(staged_frame)
                if digest != frame["sha256"]:
                    raise ValueError("transition observation frame hash mismatch")
                transition_frames[relative] = digest
    except Exception:
        stage_context.cleanup()
        raise
    style_path = _stage_copy(job_dir, stage_dir, "templates/visual-style.json")
    timings_path = _stage_copy(job_dir, stage_dir, "artifacts/05_assets_audio/timings.json")
    _stage_copy(job_dir, stage_dir, "artifacts/05_assets_audio/audio_plan.json")
    _stage_copy(job_dir, stage_dir, word_timings_path.relative_to(job_dir).as_posix())
    asset_manifest_path = _stage_copy(job_dir, stage_dir, "artifacts/05_assets_audio/asset_manifest.json")
    source_manifest_path = _stage_copy(job_dir, stage_dir, "inputs/manifest.json")
    _stage_copy(job_dir, stage_dir, script_relative)
    for item in asset_manifest["assets"]:
        value = item.get("file")
        if isinstance(value, str) and not Path(value).is_absolute():
            _stage_copy(job_dir, stage_dir, value)
    timeline_schema = _schema("timeline.schema.json")
    timelines = []
    for reference in batch["decisions"]:
        timeline_path = job_file(job_dir, reference["timeline_path"])
        if sha256_path(timeline_path) != reference["timeline_sha256"]:
            raise ValueError("timeline integrity mismatch")
        timeline = _read(timeline_path, "timeline.json")
        if not schema_matches(timeline, timeline_schema):
            raise ValueError("schema validation failed: timeline.schema.json")
        _timeline_qa(timeline)
        staged_timeline = _stage_copy(job_dir, stage_dir, reference["timeline_path"])
        timelines.append((reference, timeline_path, staged_timeline, timeline))

    variants = []
    preview_hashes = set()
    transition_review_frames = {}
    for reference, source_timeline_path, timeline_path, timeline in timelines:
        variant_id = reference["variant_id"]
        variant_dir = stage_dir / f"renders/variants/{variant_id}"
        variant_dir.mkdir(parents=True, exist_ok=True)
        sfx_stem_report = sfx_preview_report = None
        full_preview_path = variant_dir / "preview.mp4"
        with tempfile.TemporaryDirectory(prefix=".compose-", dir=variant_dir) as temporary_name:
            temporary = Path(temporary_name)
            anchor_staged = temporary / "anchor-cut.mp4"
            mixed = temporary / "mixed.m4a"
            partial = temporary / "preview.mp4"
            anchor_report = render_anchor_cut(source_timeline_path, anchor_staged)
            mix_audio(voice, music, None, mixed, {
                "duration_us": audio_plan["duration_us"], "voice_lufs": -16.0,
                "bgm_gain": 0.18,
            })
            _mux(anchor_staged, mixed, partial)
            preview_report = inspect_media(
                partial, expected_duration_us=timeline["duration_us"],
                canvas=timeline["canvas"],
            )
            preview_report.update(inspect_loudness(partial))
            if preview_report["sha256"] in preview_hashes:
                raise ValueError("duplicate preview hash")
            preview_hashes.add(preview_report["sha256"])
            anchor_path = variant_dir / "anchor-cut.mp4"
            preview_path = variant_dir / "preview.mp4"
            anchor_staged.replace(anchor_path)
            publish_preview(
                partial,
                preview_path,
                probe=lambda path, timeline=timeline: inspect_media(
                    path, expected_duration_us=timeline["duration_us"],
                    canvas=timeline["canvas"],
                ),
            )
            if variant_id == packaging["selected_variant_id"]:
                decisions = [
                    item for item in packaging["sfx_packaging"]["decisions"]
                    if item["variant_id"] == variant_id
                ]
                stem_staged = temporary / "sfx-stem.wav"
                sfx_stem_report = render_sfx_stem(
                    decisions, sfx_assets, stem_staged, timeline["duration_us"],
                )
                if sfx_stem_report["status"] == "rendered":
                    sfx_mixed = temporary / "sfx-mixed.m4a"
                    sfx_partial = temporary / "sfx-preview.mp4"
                    mix_audio(voice, music, stem_staged, sfx_mixed, {
                        "duration_us": audio_plan["duration_us"], "voice_lufs": -16.0,
                        "bgm_gain": 0.18,
                    })
                    _mux(anchor_path, sfx_mixed, sfx_partial)
                    sfx_preview_report = inspect_media(
                        sfx_partial, expected_duration_us=timeline["duration_us"],
                        canvas=timeline["canvas"],
                    )
                    sfx_preview_report.update(inspect_loudness(sfx_partial))
                    if sfx_preview_report["true_peak_db"] > -1.0:
                        raise RuntimeError("SFX preview true peak exceeds -1.0 dBTP")
                    stem_path = variant_dir / "sfx-stem.wav"
                    sfx_preview_path = variant_dir / "sfx-preview.mp4"
                    stem_staged.replace(stem_path)
                    publish_preview(
                        sfx_partial, sfx_preview_path,
                        probe=lambda path, timeline=timeline: inspect_media(
                            path, expected_duration_us=timeline["duration_us"],
                            canvas=timeline["canvas"],
                        ),
                    )
                    full_preview_path = sfx_preview_path
        variants.append({
            "variant_id": variant_id, "timeline_sha256": reference["timeline_sha256"],
            "anchor_cut": {"path": f"renders/variants/{variant_id}/anchor-cut.mp4", **anchor_report},
            "preview": {"path": f"renders/variants/{variant_id}/preview.mp4", **preview_report},
            "caption_safety": check_caption_safety(
                build_caption_groups(
                    timed_segments, word_timings["words"],
                    assignments[variant_id]["preset_id"],
                ),
                assignments[variant_id], timeline["canvas"], safe_area,
                occupied_by_variant.get(variant_id, []),
            ),
        })
        if sfx_stem_report and sfx_stem_report["status"] == "rendered":
            variants[-1]["sfx_stem"] = {
                "path": f"renders/variants/{variant_id}/sfx-stem.wav",
                **sfx_stem_report,
            }
            variants[-1]["sfx_preview"] = {
                "path": f"renders/variants/{variant_id}/sfx-preview.mp4",
                **sfx_preview_report,
            }
        hyperframes_dir = variant_dir / "hyperframes"
        caption_project_dir = hyperframes_dir / "caption-project"
        caption_preview = hyperframes_dir / "caption-preview.mp4"
        try:
            build_hyperframes_project(
                packaging_path, style_path, caption_project_dir,
                timeline_path=timeline_path, timings_path=timings_path,
                asset_manifest_path=asset_manifest_path,
                source_manifest_path=source_manifest_path, preview_path=preview_path,
                fps=round(job["fps"]), layers=("caption_motion",),
            )
            caption_verification = verify_hyperframes_project(
                caption_project_dir, command=(str(runtime),),
                render_output=caption_preview,
                expected_duration_us=timeline["duration_us"], canvas=timeline["canvas"],
                fps=round(job["fps"]),
            )
        except Exception:
            stage_context.cleanup()
            raise
        _schema_bound(caption_verification, "hyperframes-verification.schema.json")
        if (
            caption_verification.get("layers") != ["caption_motion"]
            or caption_verification.get("rendered_layers") != ["caption_motion"]
            or caption_verification.get("render", {}).get("path") != "caption-preview.mp4"
        ):
            raise ValueError("caption verification evidence mismatch")
        caption_verification_path = caption_project_dir / "verification.json"
        variants[-1]["caption_preview"] = {
            **caption_verification["render"],
            "path": f"renders/variants/{variant_id}/hyperframes/caption-preview.mp4",
            "sha256": sha256_path(caption_preview),
        }
        variants[-1]["caption_verification"] = {
            "path": f"renders/variants/{variant_id}/hyperframes/caption-project/verification.json",
            "sha256": sha256_path(caption_verification_path),
        }
        if variant_id != packaging["selected_variant_id"]:
            continue
        try:
            build_hyperframes_project(
                packaging_path, style_path, hyperframes_dir,
                timeline_path=timeline_path, timings_path=timings_path,
                asset_manifest_path=asset_manifest_path,
                source_manifest_path=source_manifest_path, preview_path=full_preview_path, fps=round(job["fps"]),
            )
            verification = verify_hyperframes_project(
                hyperframes_dir, command=(str(runtime),),
                render_output=hyperframes_dir / "preview.mp4",
                expected_duration_us=timeline["duration_us"], canvas=timeline["canvas"], fps=round(job["fps"]),
            )
        except Exception:
            stage_context.cleanup()
            raise
        verification_path = hyperframes_dir / "verification.json"
        hyperframes_preview = hyperframes_dir / "preview.mp4"
        try:
            _schema_bound(verification, "hyperframes-verification.schema.json")
            hyperframes_preview_sha256 = sha256_path(hyperframes_preview)
            if verification.get("render", {}).get("sha256") != hyperframes_preview_sha256:
                raise ValueError("HyperFrames preview verification mismatch")
            variants[-1]["hyperframes_preview"] = {
                **verification["render"],
                "path": f"renders/variants/{variant_id}/hyperframes/preview.mp4",
            }
            variants[-1]["hyperframes_preview"]["sha256"] = hyperframes_preview_sha256
            variants[-1]["hyperframes_verification"] = {
                "path": f"renders/variants/{variant_id}/hyperframes/verification.json",
                "sha256": sha256_path(verification_path),
            }
            transition_review, review_frames = _transition_review_evidence(
                stage_dir, variant_id, hyperframes_preview,
                packaging["transition_motion"]["decisions"], transition_observations,
                fps=round(job["fps"]), duration_us=timeline["duration_us"],
            )
            variants[-1]["transition_review"] = transition_review
            transition_review_frames.update(review_frames)
        except Exception:
            stage_context.cleanup()
            raise
        packaging_variant = next(item for item in packaging["variants"] if item["variant_id"] == variant_id)
        packaging_variant["hyperframes"] = {
            "status": "portable_verified",
            "preview_path": f"renders/variants/{variant_id}/hyperframes/preview.mp4",
            "preview_sha256": hyperframes_preview_sha256,
            "verification_path": f"renders/variants/{variant_id}/hyperframes/verification.json",
            "verification_sha256": sha256_path(verification_path),
        }

    packaging["caption_motion"]["state"] = "portable_verified"
    packaging["dynamic_packaging"]["state"] = "portable_verified"
    packaging["transition_motion"]["state"] = "portable_verified"
    verify_formal_packaging(packaging, job_dir=stage_dir)
    _schema_bound(packaging, "packaging.schema.json")
    atomic_write_json(packaging_path, packaging)
    staged_sfx_dir = artifact_dir / "sfx-assets"
    selected_sfx_assets = []
    for decision in packaging["sfx_packaging"]["decisions"]:
        if (
            decision["variant_id"] != packaging["selected_variant_id"]
            or decision["state"] != "selected"
            or any(item["asset_id"] == decision["asset_id"] for item in selected_sfx_assets)
        ):
            continue
        source = sfx_assets[decision["asset_id"]]
        destination = staged_sfx_dir / f'{decision["asset_id"]}.mp3'
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        selected_sfx_assets.append({
            "asset_id": decision["asset_id"],
            "path": destination.relative_to(stage_dir).as_posix(),
            "sha256": sha256_path(destination),
        })

    report = {
        "schema_version": "1.0.0", "artifact_id": "render_report", "job_id": job["job_id"],
        "revision": revision, "generated_at": utc_now(),
        "produced_by": {"stage": "07_compose", "module": "tiktok-smart-remixer", "version": "2.0.0"},
        "input_refs": [{"ref_type": "artifact", "ref_id": "packaging", "revision": revision}],
        "extensions": {}, "version": "1.0", "run_id": batch["run_id"],
        "status": "awaiting_content_review",
        "qa": {
            "contract": {"status": "passed"}, "media": {"status": "passed"},
            "timeline": {"status": "passed"}, "content": {"status": "awaiting_gate_05"},
        },
        "variants": variants,
    }
    report["sfx_evidence"] = _current_sfx_evidence(stage_dir, packaging)
    verify_sfx_render_evidence(stage_dir, packaging, report)
    _schema_bound(report, "render-report.schema.json")
    report_path = artifact_dir / "render_report.json"
    atomic_write_json(report_path, report)

    outputs = [
        {"artifact_id": "packaging", "revision": revision, "path": "artifacts/07_compose/packaging.json", "sha256": sha256_path(packaging_path)},
        {"artifact_id": "render_report", "revision": revision, "path": "artifacts/07_compose/render_report.json", "sha256": sha256_path(report_path)},
        {"artifact_id": "dynamic_packaging_observations", "revision": revision, "path": observations_relative, "sha256": sha256_path(stage_dir / observations_relative)},
        {"artifact_id": "transition_observations", "revision": revision, "path": transition_relative, "sha256": sha256_path(stage_dir / transition_relative)},
    ]
    outputs.extend({
        "artifact_id": f'sfx_asset_{item["asset_id"]}', "revision": revision,
        "path": item["path"], "sha256": item["sha256"],
    } for item in selected_sfx_assets)
    outputs.extend({
        "artifact_id": f"transition_observation_frame_{index:03d}",
        "revision": revision, "path": relative, "sha256": digest,
    } for index, (relative, digest) in enumerate(sorted(transition_frames.items()), 1))
    outputs.extend({
        "artifact_id": f"transition_review_frame_{index:03d}",
        "revision": revision, "path": relative, "sha256": digest,
    } for index, (relative, digest) in enumerate(sorted(transition_review_frames.items()), 1))
    for item in variants:
        for kind in ("anchor_cut", "preview", "sfx_stem", "sfx_preview", "caption_preview", "caption_verification", "hyperframes_preview", "hyperframes_verification"):
            if kind not in item:
                continue
            outputs.append({
                "artifact_id": f"{kind}_{item['variant_id']}", "revision": revision,
                "path": item[kind]["path"], "sha256": item[kind]["sha256"],
            })
    evidence = []
    for output in outputs:
        if output["path"].endswith(".json"):
            schema_name = (
                "packaging.schema.json" if output["artifact_id"] == "packaging"
                else "dynamic-packaging-observations.schema.json" if output["artifact_id"] == "dynamic_packaging_observations"
                else "transition-observations.schema.json" if output["artifact_id"] == "transition_observations"
                else "hyperframes-verification.schema.json" if "verification_" in output["artifact_id"]
                else "render-report.schema.json"
            )
            schema_path = f"artifacts/07_compose/schemas/{schema_name}"
            evidence.append({"path": output["path"], "sha256": output["sha256"], "schema_path": schema_path, "schema_sha256": sha256_path(stage_dir / schema_path), "media": "not_applicable"})
        else:
            evidence.append({
                "path": output["path"], "sha256": output["sha256"],
                "media": "not_applicable" if output["artifact_id"].startswith(
                    "transition_observation_frame_"
                ) else "passed",
            })
    validation_path = stage_dir / "reviews/gate_05/07_compose.validation.json"
    atomic_write_json(validation_path, {"stage_id": "07_compose", "status": "passed", "outputs": evidence})
    publish_pairs = []
    publish_pairs.append((
        staged_sfx_dir if staged_sfx_dir.is_dir() else None,
        job_file(job_dir, "artifacts/07_compose/sfx-assets"),
    ))
    for item in variants:
        variant_id = item["variant_id"]
        staged_variant = stage_dir / f"renders/variants/{variant_id}"
        official_variant = job_file(job_dir, f"renders/variants/{variant_id}")
        publish_pairs.extend([
            (staged_variant / "anchor-cut.mp4", official_variant / "anchor-cut.mp4"),
            (staged_variant / "preview.mp4", official_variant / "preview.mp4"),
            (staged_variant / "hyperframes", official_variant / "hyperframes"),
        ])
        for name in ("sfx-stem.wav", "sfx-preview.mp4"):
            if (staged_variant / name).is_file():
                publish_pairs.append((staged_variant / name, official_variant / name))
            else:
                publish_pairs.append((None, official_variant / name))
    for relative in (
        "artifacts/07_compose/schemas/packaging.schema.json",
        "artifacts/07_compose/schemas/render-report.schema.json",
        "artifacts/07_compose/schemas/hyperframes-verification.schema.json",
        "artifacts/07_compose/schemas/dynamic-packaging-observations.schema.json",
        "artifacts/07_compose/schemas/transition-observations.schema.json",
        "artifacts/07_compose/dynamic_packaging_observations.json",
        "artifacts/07_compose/transition_observations.json",
        "artifacts/07_compose/packaging.json",
        "artifacts/07_compose/render_report.json",
        "reviews/gate_05/07_compose.validation.json",
    ):
        publish_pairs.append((stage_dir / relative, job_dir / relative))
    publish_pairs.extend(
        (stage_dir / relative, job_dir / relative)
        for relative in sorted(transition_frames)
    )
    publish_pairs.extend(
        (stage_dir / relative, job_dir / relative)
        for relative in sorted(transition_review_frames)
    )
    try:
        _publish_batch(publish_pairs, stage_dir / ".backup")
    except Exception:
        stage_context.cleanup()
        raise
    validation_sha256 = sha256_path(job_dir / "reviews/gate_05/07_compose.validation.json")
    stage_context.cleanup()
    return {
        "status": "completed", "outputs": outputs,
        "validation": {"status": "passed", "report_path": "reviews/gate_05/07_compose.validation.json", "report_sha256": validation_sha256},
    }
