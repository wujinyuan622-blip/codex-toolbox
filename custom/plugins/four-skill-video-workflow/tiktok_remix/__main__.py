import argparse
import json
import os
import sys
from pathlib import Path

def _bounded(name: str, minimum: int, maximum: int):
    def parse(value: str) -> int:
        try:
            number = int(value)
        except ValueError as error:
            raise argparse.ArgumentTypeError(f"{name} must be in {minimum}..{maximum}") from error
        if not minimum <= number <= maximum:
            raise argparse.ArgumentTypeError(f"{name} must be in {minimum}..{maximum}")
        return number
    return parse


def _remix_progress(event: dict) -> None:
    print(json.dumps(event), file=sys.stderr)


def _handoff_run_dir(job_dir: Path, run_id: str) -> Path:
    if (
        not isinstance(run_id, str)
        or not run_id.isascii()
        or not run_id
        or not run_id[0].isalnum()
        or any(not (character.isalnum() or character in "_.-") for character in run_id)
        or all(character == "." for character in run_id)
    ):
        raise ValueError("unsafe run id")
    render_dir = (job_dir / "render").resolve()
    run_dir = (render_dir / run_id).resolve()
    try:
        run_dir.relative_to(render_dir)
    except ValueError as error:
        raise ValueError("unsafe run id") from error
    return run_dir


def main() -> int:
    parser = argparse.ArgumentParser(prog="tiktok-remix")
    commands = parser.add_subparsers(dest="command", required=True)

    init_parser = commands.add_parser("init")
    init_parser.add_argument("root", type=Path)
    init_parser.add_argument("job_id")

    validate_parser = commands.add_parser("validate")
    validate_parser.add_argument("job_dir", type=Path)

    verify_parser = commands.add_parser("verify")
    verify_parser.add_argument("--level", choices=("smoke", "focused", "full"), required=True)
    verify_parser.add_argument("--report", type=Path, default=Path("test-report.json"))
    verify_parser.add_argument("--job-dir", type=Path)

    friendly_parser = commands.add_parser("friendly")
    friendly_commands = friendly_parser.add_subparsers(dest="friendly_command", required=True)
    friendly_gate0_parser = friendly_commands.add_parser("gate0")
    friendly_gate0_parser.add_argument("video_dir", type=Path)
    friendly_gate0_parser.add_argument("product_image_dir", type=Path)
    friendly_gate0_parser.add_argument("--language")
    friendly_gate0_parser.add_argument("--commercial-authorization")
    friendly_status_parser = friendly_commands.add_parser("status")
    friendly_status_parser.add_argument("job_dir", type=Path, nargs="?")
    friendly_reviews_parser = friendly_commands.add_parser("reviews")
    friendly_reviews_parser.add_argument("job_dir", type=Path)

    release_parser = commands.add_parser("release")
    release_commands = release_parser.add_subparsers(dest="release_command", required=True)
    release_build_parser = release_commands.add_parser("build")
    release_build_parser.add_argument("destination", type=Path)
    release_check_parser = release_commands.add_parser("check")
    release_check_parser.add_argument("package", type=Path)

    workflow_parser = commands.add_parser("workflow")
    workflow_commands = workflow_parser.add_subparsers(dest="workflow_command", required=True)
    workflow_start_parser = workflow_commands.add_parser("start")
    workflow_start_parser.add_argument("job_dir", type=Path)
    workflow_start_parser.add_argument("--workers", type=_bounded("workers", 1, 8), default=4)
    workflow_resume_parser = workflow_commands.add_parser("resume")
    workflow_resume_parser.add_argument("job_dir", type=Path)
    workflow_resume_parser.add_argument("--workers", type=_bounded("workers", 1, 8), default=4)
    workflow_gate_one_parser = workflow_commands.add_parser("gate1")
    workflow_gate_one_parser.add_argument("job_dir", type=Path)
    workflow_gate_one_parser.add_argument("--handoff", type=Path, required=True)
    workflow_gate_one_parser.add_argument("--workers", type=_bounded("workers", 1, 8), default=4)
    workflow_review_parser = workflow_commands.add_parser("review")
    workflow_review_parser.add_argument("job_dir", type=Path)
    workflow_review_parser.add_argument("--gate", choices=tuple(f"gate_{index:02d}" for index in range(1, 7)), default="gate_01")
    workflow_review_parser.add_argument("--host", choices=("127.0.0.1",), default="127.0.0.1")
    workflow_review_parser.add_argument("--port", type=_bounded("port", 0, 65535), default=0)
    workflow_approve_parser = workflow_commands.add_parser("approve")
    workflow_approve_parser.add_argument("job_dir", type=Path)
    workflow_approve_parser.add_argument("--gate", required=True)
    workflow_approve_parser.add_argument(
        "--decision", choices=("approved", "rejected", "changes_requested"), required=True,
    )
    workflow_approve_parser.add_argument("--comment", default="")
    workflow_approve_parser.add_argument(
        "--decided-by-type",
        choices=("human", "simulated_test_controller"),
        default="human",
    )
    workflow_approve_parser.add_argument("--decided-by-name", default="operator")
    workflow_status_parser = workflow_commands.add_parser("status")
    workflow_status_parser.add_argument("job_dir", type=Path)
    workflow_inspect_parser = workflow_commands.add_parser("inspect")
    workflow_inspect_parser.add_argument("job_dir", type=Path)

    materials_parser = commands.add_parser("materials")
    material_commands = materials_parser.add_subparsers(
        dest="material_command",
        required=True,
    )
    scan_parser = material_commands.add_parser("scan")
    scan_parser.add_argument("job_dir", type=Path)
    scan_parser.add_argument("source_dir", type=Path)
    prepare_parser = material_commands.add_parser("prepare")
    prepare_parser.add_argument("job_dir", type=Path)
    prepare_parser.add_argument(
        "--scene-threshold",
        type=float,
        default=0.28,
    )
    build_parser = material_commands.add_parser("build")
    build_parser.add_argument("job_dir", type=Path)
    check_parser = material_commands.add_parser("check")
    check_parser.add_argument("job_dir", type=Path)
    review_parser = material_commands.add_parser("review")
    review_parser.add_argument("job_dir", type=Path)
    material_approve_parser = material_commands.add_parser("approve")
    material_approve_parser.add_argument("job_dir", type=Path)
    material_approve_parser.add_argument("--gate", choices=("gate_1a", "gate_1b"), required=True)
    material_approve_parser.add_argument("--decisions", type=Path, required=True)
    material_approve_parser.add_argument("--comment", default="")
    material_approve_parser.add_argument(
        "--decided-by-type",
        choices=("human", "simulated_test_controller"),
        default="human",
    )
    material_approve_parser.add_argument("--decided-by-name", default="operator")
    material_package_parser = material_commands.add_parser("package")
    material_package_parser.add_argument("job_dir", type=Path)

    scripts_parser = commands.add_parser("scripts")
    script_commands = scripts_parser.add_subparsers(
        dest="script_command",
        required=True,
    )
    script_check_parser = script_commands.add_parser("check")
    script_check_parser.add_argument("job_dir", type=Path)
    script_routes_parser = script_commands.add_parser("routes")
    script_routes_parser.add_argument("job_dir", type=Path)

    audio_parser = commands.add_parser("audio")
    audio_commands = audio_parser.add_subparsers(
        dest="audio_command",
        required=True,
    )
    audio_prepare_parser = audio_commands.add_parser("prepare")
    audio_prepare_parser.add_argument("job_dir", type=Path)
    audio_prepare_parser.add_argument("--music-library", type=Path)
    audio_build_parser = audio_commands.add_parser("build")
    audio_build_parser.add_argument("job_dir", type=Path)
    audio_check_parser = audio_commands.add_parser("check")
    audio_check_parser.add_argument("job_dir", type=Path)
    audio_voices_parser = audio_commands.add_parser("voices")
    audio_voices_commands = audio_voices_parser.add_subparsers(
        dest="audio_voices_command", required=True,
    )
    audio_voices_plan_parser = audio_voices_commands.add_parser("plan")
    audio_voices_plan_parser.add_argument("batch_job_dir", type=Path)
    audio_voices_run_parser = audio_voices_commands.add_parser("run")
    audio_voices_run_parser.add_argument("batch_job_dir", type=Path)
    audio_voices_run_parser.add_argument("--music-library", type=Path, required=True)
    audio_voices_check_parser = audio_voices_commands.add_parser("check")
    audio_voices_check_parser.add_argument("batch_job_dir", type=Path)
    audio_voices_handoff_parser = audio_voices_commands.add_parser("handoff")
    audio_voices_handoff_parser.add_argument("batch_job_dir", type=Path)

    remix_parser = commands.add_parser("remix")
    remix_commands = remix_parser.add_subparsers(dest="remix_command", required=True)
    count = _bounded("count", 5, 100)
    workers = _bounded("workers", 1, 8)
    remix_plan_parser = remix_commands.add_parser("plan")
    remix_plan_parser.add_argument("job_dir", type=Path)
    remix_plan_parser.add_argument("--count", type=count, required=True)
    remix_run_parser = remix_commands.add_parser("run")
    remix_run_parser.add_argument("job_dir", type=Path)
    remix_run_parser.add_argument("--count", type=count, required=True)
    remix_run_parser.add_argument(
        "--workers", type=workers,
        default=min(4, max(1, (os.cpu_count() or 1) // 2)),
    )
    remix_resume_parser = remix_commands.add_parser("resume")
    remix_resume_parser.add_argument("job_dir", type=Path)
    remix_resume_parser.add_argument("run_id_positional", nargs="?")
    remix_resume_parser.add_argument("--run-id")
    remix_resume_parser.add_argument(
        "--workers", type=workers,
        default=min(4, max(1, (os.cpu_count() or 1) // 2)),
    )
    remix_resume_parser.add_argument("--registry", type=Path)
    remix_resume_parser.add_argument("--capcut-template", type=Path)
    remix_resume_parser.add_argument("--jianying-profile", type=Path)
    remix_handoff_parser = remix_commands.add_parser("handoff")
    remix_handoff_parser.add_argument("job_dir", type=Path)
    remix_handoff_parser.add_argument("--run-id", required=True)
    remix_handoff_parser.add_argument("--target", choices=("capcut", "jianying"), required=True)
    remix_handoff_parser.add_argument("--template-draft", type=Path)
    remix_handoff_parser.add_argument("--jianying-profile", type=Path)
    remix_package_parser = remix_commands.add_parser("package")
    remix_package_parser.add_argument("job_dir", type=Path)
    remix_package_parser.add_argument("--run-id", required=True)
    remix_package_parser.add_argument("--registry", type=Path, required=True)
    remix_package_parser.add_argument("--capcut-template", type=Path, required=True)
    remix_package_parser.add_argument("--jianying-profile", type=Path, required=True)
    remix_package_parser.add_argument(
        "--workers", type=workers,
        default=min(4, max(1, (os.cpu_count() or 1) // 2)),
    )

    args = parser.parse_args()
    if args.command == "audio" and args.audio_command == "voices":
        from .multi_voice import (
            build_audio_handoff,
            check_multi_voice,
            plan_multi_voice,
            run_multi_voice,
            write_multi_voice_evidence,
        )

        try:
            if args.audio_voices_command == "plan":
                result = plan_multi_voice(args.batch_job_dir)
            elif args.audio_voices_command == "run":
                result = run_multi_voice(args.batch_job_dir, args.music_library)
                if result["status"] == "completed":
                    write_multi_voice_evidence(args.batch_job_dir)
                print(json.dumps(result, ensure_ascii=False))
                return 0 if result["status"] == "completed" else 1
            elif args.audio_voices_command == "handoff":
                result = build_audio_handoff(args.batch_job_dir)
            else:
                errors = check_multi_voice(args.batch_job_dir)
                print("\n".join(errors) if errors else "valid")
                return bool(errors)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        except (OSError, ValueError, json.JSONDecodeError) as error:
            print(f"error: {error}", file=sys.stderr)
            return 1

    if args.command in {"init", "validate", "audio", "scripts", "materials", "remix"}:
        from .framework import init_job, validate_job
    if args.command == "audio":
        from .audio import build_audio, check_audio, prepare_audio
    elif args.command == "friendly":
        from .friendly import gate0_intake, progress_view, write_review_pages
        from .workflow import status as workflow_status
    elif args.command == "release":
        from .release import build_release, validate_release
    elif args.command == "verify":
        from .testing import run_test_level
    elif args.command == "workflow":
        from .workflow import approve as approve_workflow
        from .workflow import default_stage_runners
        from .workflow import inspect as inspect_workflow
        from .workflow import resume as resume_workflow
        from .workflow import resume_gate_one
        from .workflow import review_server
        from .workflow import start as start_workflow
        from .workflow import status as workflow_status
    elif args.command == "remix":
        from .editor_handoff import build_jianying_package, handoff_capcut
        from .jianying_ui import run_jianying_queue
        from .remixer import fingerprint_inputs, plan_batch, run_batch, run_packaging
    elif args.command == "scripts":
        from .proposal import build_skill2_routes
        from .scripts import check_script
    elif args.command == "materials":
        from .materials import (
            approve_skill1_subgate,
            build_materials,
            build_skill1_gate_reviews,
            check_materials,
            package_skill1_handoff,
            prepare_materials,
            require_binary,
            scan_materials,
        )

    if args.command == "init":
        print(init_job(args.root, args.job_id))
        return 0

    if args.command == "validate":
        errors = validate_job(args.job_dir)
        print("\n".join(errors) if errors else "valid")
        return bool(errors)

    if args.command == "verify":
        report = run_test_level(args.level, args.report, job_dir=args.job_dir)
        print(json.dumps({
            "level": report["level"], "status": report["status"],
            "report_path": str(args.report.resolve()),
        }))
        return 0 if report["code_tests"]["status"] == "passed" else 1

    if args.command == "friendly":
        try:
            if args.friendly_command == "gate0":
                result = gate0_intake(
                    args.video_dir,
                    args.product_image_dir,
                    output_language=args.language,
                    commercial_authorization=args.commercial_authorization,
                )
                print(result["review_markdown"])
                return 0
            if args.friendly_command == "reviews":
                print(json.dumps(write_review_pages(args.job_dir), ensure_ascii=False))
                return 0
            view = progress_view(workflow_status(args.job_dir) if args.job_dir else None)
            print(f"当前：{view['current_page']}（{view['current']}）")
            print(f"已完成：{'、'.join(view['completed_gates']) or '尚未批准 Gate'}")
            print(f"下一步：{view['next']}")
            print(f"进度：{view['public_progress_bar']}")
            print(f"剩余：{view['remaining_page_count']} 个审核页面")
            return 0
        except (OSError, ValueError) as error:
            print(f"无法继续：{error}", file=sys.stderr)
            return 1

    if args.command == "release":
        try:
            result = (
                build_release(Path(__file__).resolve().parents[1], args.destination)
                if args.release_command == "build"
                else validate_release(args.package)
            )
            print(json.dumps(result, ensure_ascii=False))
            return 0
        except (OSError, ValueError, json.JSONDecodeError) as error:
            print(f"release failed: {error}", file=sys.stderr)
            return 1

    if args.command == "workflow":
        try:
            if args.workflow_command == "start":
                result = start_workflow(
                    args.job_dir,
                    stage_runners=default_stage_runners(preview_workers=args.workers),
                )
            elif args.workflow_command == "resume":
                result = resume_workflow(
                    args.job_dir,
                    stage_runners=default_stage_runners(preview_workers=args.workers),
                )
            elif args.workflow_command == "gate1":
                result = resume_gate_one(
                    args.job_dir, args.handoff, workers=args.workers,
                )
            elif args.workflow_command == "review":
                page = args.job_dir / "reviews" / args.gate / "index.html"
                if not page.is_file():
                    raise ValueError(f"review page not found: {args.gate}")
                server = review_server(args.job_dir, host=args.host, port=args.port)
                print(json.dumps({
                    "status": "serving", "gate_id": args.gate,
                    "url": f"http://{args.host}:{server.server_port}/reviews/{args.gate}/index.html",
                }, ensure_ascii=False), flush=True)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
                finally:
                    server.server_close()
                return 0
            elif args.workflow_command == "approve":
                result = approve_workflow(
                    args.job_dir,
                    args.gate,
                    args.decision,
                    args.comment,
                    args.decided_by_type,
                    args.decided_by_name,
                )
            elif args.workflow_command == "inspect":
                result = inspect_workflow(args.job_dir)
            else:
                result = workflow_status(args.job_dir)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        except (OSError, RuntimeError, ValueError) as error:
            print(f"error: {error}", file=sys.stderr)
            return 1

    if args.command == "remix":
        errors = validate_job(args.job_dir)
        if errors:
            print("\n".join(errors), file=sys.stderr)
            return 1
        try:
            if args.remix_command == "package":
                run_dir = _handoff_run_dir(args.job_dir, args.run_id)
                if not (run_dir / "batch_manifest.json").is_file():
                    raise ValueError(f"run not found: {args.run_id}")
                if not args.registry.is_file():
                    raise ValueError("registry file not found")
                if not args.capcut_template.is_dir():
                    raise ValueError("CapCut template directory not found")
                if not args.jianying_profile.is_file():
                    raise ValueError("JianYing profile file not found")
                report = run_packaging(
                    run_dir, args.registry, args.workers, _remix_progress,
                    capcut_template=args.capcut_template,
                    jianying_profile=args.jianying_profile,
                )
                print(json.dumps({"run_id": args.run_id, **report}))
                return 0 if report["status"] == "completed" else 1
            if args.remix_command == "handoff":
                run_dir = _handoff_run_dir(args.job_dir, args.run_id)
                if not (run_dir / "batch_manifest.json").is_file():
                    raise ValueError(f"run not found: {args.run_id}")
                if args.target == "capcut":
                    report = handoff_capcut(run_dir, ("capcut",), args.template_draft)
                else:
                    report = run_jianying_queue(
                        build_jianying_package(run_dir),
                        profile_path=args.jianying_profile,
                    )
                print(json.dumps({"run_id": args.run_id, **report}))
                return 0 if report["status"] == "completed" else 1
            if args.remix_command == "plan":
                batch = plan_batch(args.job_dir, args.count)
                manifest_path = args.job_dir / "render" / batch["run_id"] / "batch_manifest.json"
                print(json.dumps({
                    "run_id": batch["run_id"],
                    "requested_count": batch["requested_count"],
                    "manifest_path": str(manifest_path.resolve()),
                }))
                return 0
            if args.remix_command == "run":
                batch = plan_batch(args.job_dir, args.count)
                run_dir = args.job_dir / "render" / batch["run_id"]
            else:
                run_id = args.run_id or args.run_id_positional
                if not run_id:
                    raise ValueError("resume requires --run-id")
                run_dir = args.job_dir / "render" / run_id
                manifest_path = run_dir / "batch_manifest.json"
                if not manifest_path.is_file():
                    raise ValueError(f"run not found: {run_id}")
                batch = json.loads(manifest_path.read_text(encoding="utf-8"))
                fresh_v1 = fingerprint_inputs(args.job_dir) != batch["input_fingerprint"]
                if fresh_v1:
                    batch = plan_batch(args.job_dir, batch["requested_count"])
                    run_dir = args.job_dir / "render" / batch["run_id"]
                packaging_paths = (
                    args.registry, args.capcut_template, args.jianying_profile,
                )
                if any(path is not None for path in packaging_paths) and any(
                    path is None for path in packaging_paths
                ):
                    raise ValueError("resume packaging requires registry, CapCut template, and JianYing profile")
                if all(path is not None for path in packaging_paths):
                    if not args.registry.is_file():
                        raise ValueError("registry file not found")
                    if not args.capcut_template.is_dir():
                        raise ValueError("CapCut template directory not found")
                    if not args.jianying_profile.is_file():
                        raise ValueError("JianYing profile file not found")
                    roughcut_report = run_batch(
                        run_dir, batch["input_fingerprint"], args.workers, _remix_progress,
                    )
                    if (
                        roughcut_report.get("status") != "completed"
                        or roughcut_report.get("failed")
                        or roughcut_report.get("pending")
                        or len(roughcut_report.get("completed", [])) != batch["requested_count"]
                    ):
                        print(json.dumps({"run_id": batch["run_id"], **roughcut_report}))
                        return 1
                    report = run_packaging(
                        run_dir, args.registry, args.workers, _remix_progress,
                        capcut_template=args.capcut_template,
                        jianying_profile=args.jianying_profile,
                    )
                    print(json.dumps({"run_id": batch["run_id"], **report}))
                    return 0 if report["status"] == "completed" else 1
                if fresh_v1:
                    report = run_batch(run_dir, batch["input_fingerprint"], args.workers, _remix_progress)
                    print(json.dumps({"run_id": batch["run_id"], **report}))
                    return 0 if report["status"] == "completed" else 1
            report = run_batch(run_dir, batch["input_fingerprint"], args.workers, _remix_progress)
            print(json.dumps({"run_id": batch["run_id"], **report}))
            return 0 if report["status"] == "completed" else 1
        except (OSError, RuntimeError, ValueError) as error:
            print(f"error: {error}", file=sys.stderr)
            return 1

    errors = validate_job(args.job_dir)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    if args.command == "scripts":
        if args.script_command == "routes":
            try:
                result = build_skill2_routes(args.job_dir)
                print(json.dumps({
                    "candidates": len(result["structure_routes"]["candidates"]),
                    "evaluations": len(result["structure_routes"]["evaluations"]),
                    "review_path": "reviews/gate_02/structure_routes.html",
                }, ensure_ascii=False))
                return 0
            except (OSError, RuntimeError, ValueError) as error:
                print(f"error: {error}", file=sys.stderr)
                return 1
        errors = check_script(args.job_dir)
        print("\n".join(errors) if errors else "valid")
        return bool(errors)

    try:
        if args.command == "audio":
            if args.audio_command == "prepare":
                result = prepare_audio(args.job_dir, args.music_library)
                status = "reused" if result["cached"] else "prepared"
                print(
                    f"{status} {result['duration']:.3f}s voice "
                    f"with {result['candidates']} music candidates"
                )
                return 0
            if args.audio_command == "build":
                result = build_audio(args.job_dir)
                print(
                    f"built {result['duration']:.3f}s voice "
                    f"with {result['variants']} music variants"
                )
                return 0
            errors = check_audio(args.job_dir)
            print("\n".join(errors) if errors else "valid")
            return bool(errors)

        if args.material_command == "scan":
            if not args.source_dir.is_dir():
                raise ValueError(f"source directory not found: {args.source_dir}")
            require_binary("ffprobe")
            result = scan_materials(args.job_dir, args.source_dir)
            print(f"scanned {len(result['files'])}")
            return 0
        if args.material_command == "prepare":
            require_binary("ffmpeg")
            result = prepare_materials(
                args.job_dir,
                threshold=args.scene_threshold,
            )
            print(f"prepared {len(result['candidates'])}")
            return 0
        if args.material_command == "build":
            require_binary("ffmpeg")
            result = build_materials(args.job_dir)
            print(f"built {len(result['clips'])}")
            return 0
        if args.material_command == "review":
            print(json.dumps(build_skill1_gate_reviews(args.job_dir), ensure_ascii=False))
            return 0
        if args.material_command == "approve":
            if not args.decisions.is_file():
                raise ValueError("decisions file not found")
            try:
                decisions = json.loads(args.decisions.read_text(encoding="utf-8"))
            except json.JSONDecodeError as error:
                raise ValueError("invalid decisions JSON") from error
            print(json.dumps(approve_skill1_subgate(
                args.job_dir,
                args.gate,
                decisions,
                args.comment,
                args.decided_by_type,
                args.decided_by_name,
            ), ensure_ascii=False))
            return 0
        if args.material_command == "package":
            result = package_skill1_handoff(args.job_dir)
            print(json.dumps({"artifact_id": result["artifact_id"], "revision": result["revision"]}, ensure_ascii=False))
            return 0

        errors = check_materials(args.job_dir)
        print("\n".join(errors) if errors else "valid")
        return bool(errors)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
