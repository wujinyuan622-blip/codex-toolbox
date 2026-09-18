#!/usr/bin/env python3
"""Deterministic batch video remixing with FFmpeg and no Python dependencies."""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import hashlib
import json
import math
import os
import random
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


MEDIA_EXTENSIONS = {
    ".mp3",
    ".m4a",
    ".aac",
    ".wav",
    ".flac",
    ".mp4",
    ".mov",
    ".mkv",
    ".webm",
    ".m4v",
}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
DEFAULT_CONFIG = {
    "width": 1080,
    "height": 1920,
    "fps": 30,
    "hook_seconds": 3.0,
    "body_segment_seconds": 2.0,
    "speed_min": 0.97,
    "speed_max": 1.03,
    "random_seed": 20260723,
    "workers": 2,
    "video_codec": "libx264",
    "preset": "veryfast",
    "crf": 23,
    "audio_bitrate": "192k",
    "duration_tolerance_seconds": 0.15,
    "make_preview": True,
}


@dataclass(frozen=True)
class MediaInfo:
    path: Path
    duration: float
    width: int | None
    height: int | None
    has_video: bool
    has_audio: bool
    video_duration: float | None = None
    audio_duration: float | None = None


@dataclass(frozen=True)
class RenderTask:
    index: int
    audio: Path
    hook: Path
    output: Path
    seed: int


class PipelineError(RuntimeError):
    pass


def natural_key(value: str) -> list[Any]:
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", value)]


def media_files(folder: Path, video_only: bool = False) -> list[Path]:
    extensions = VIDEO_EXTENSIONS if video_only else MEDIA_EXTENSIONS
    if not folder.exists():
        return []
    return sorted(
        [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in extensions],
        key=lambda p: natural_key(p.name),
    )


def run(command: list[str], capture: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        check=False,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )


def require_tools() -> tuple[str, str]:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise PipelineError(
            "没有找到 ffmpeg/ffprobe。Mac 可先运行 `brew install ffmpeg`，安装后重试。"
        )
    return ffmpeg, ffprobe


def probe(path: Path) -> MediaInfo:
    _, ffprobe = require_tools()
    result = run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,width,height,duration",
            "-of",
            "json",
            str(path),
        ]
    )
    if result.returncode != 0:
        detail = (result.stderr or "").strip().splitlines()
        raise PipelineError(f"无法读取媒体文件：{path.name}。{detail[-1] if detail else ''}")
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    try:
        duration = float(data.get("format", {}).get("duration", 0))
    except (TypeError, ValueError):
        duration = 0
    if duration <= 0:
        raise PipelineError(f"媒体时长无效：{path.name}")

    def stream_duration(stream: dict[str, Any] | None) -> float | None:
        if not stream or stream.get("duration") in (None, "N/A"):
            return None
        try:
            return float(stream["duration"])
        except (TypeError, ValueError):
            return None

    return MediaInfo(
        path=path,
        duration=duration,
        width=int(video_stream["width"]) if video_stream and video_stream.get("width") else None,
        height=int(video_stream["height"]) if video_stream and video_stream.get("height") else None,
        has_video=video_stream is not None,
        has_audio=audio_stream is not None,
        video_duration=stream_duration(video_stream),
        audio_duration=stream_duration(audio_stream),
    )


def load_config(root: Path) -> dict[str, Any]:
    path = root / "config.json"
    if not path.exists():
        raise PipelineError(f"缺少配置文件：{path}")
    with path.open("r", encoding="utf-8") as handle:
        loaded = json.load(handle)
    config = {**DEFAULT_CONFIG, **loaded}
    if config["width"] <= 0 or config["height"] <= 0 or config["fps"] <= 0:
        raise PipelineError("config.json 中的 width、height、fps 必须大于 0。")
    if not (0.5 <= config["speed_min"] <= config["speed_max"] <= 2.0):
        raise PipelineError("速度范围不合理；请保持 0.5 到 2.0，且最小值不能大于最大值。")
    if config["hook_seconds"] <= 0 or config["body_segment_seconds"] <= 0:
        raise PipelineError("hook_seconds 和 body_segment_seconds 必须大于 0。")
    return config


def discover(root: Path) -> tuple[list[Path], list[Path], list[list[Path]]]:
    audio = media_files(root / "inputs" / "audio")
    hooks = media_files(root / "inputs" / "hooks", video_only=True)
    body_root = root / "inputs" / "body"
    groups: list[list[Path]] = []
    if body_root.exists():
        group_dirs = sorted([p for p in body_root.iterdir() if p.is_dir()], key=lambda p: natural_key(p.name))
        for folder in group_dirs:
            files = media_files(folder, video_only=True)
            if files:
                groups.append(files)
        if not groups:
            groups = [[p] for p in media_files(body_root, video_only=True)]
    return audio, hooks, groups


def validate_inputs(
    audio: list[Path], hooks: list[Path], body_groups: list[list[Path]]
) -> None:
    if not audio:
        raise PipelineError("inputs/audio 里没有音频。")
    if not hooks:
        raise PipelineError("inputs/hooks 里没有开头视频。")
    if not body_groups:
        raise PipelineError("inputs/body 里没有主体视频。")
    for path in audio:
        info = probe(path)
        if not info.has_audio:
            raise PipelineError(f"音频目录里的文件没有音轨：{path.name}")
    for path in hooks + [p for group in body_groups for p in group]:
        info = probe(path)
        if not info.has_video:
            raise PipelineError(f"视频目录里的文件没有画面：{path.name}")


def stable_seed(base_seed: int, audio: Path, hook: Path) -> int:
    digest = hashlib.sha256(f"{base_seed}|{audio.name}|{hook.name}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


def safe_name(value: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff.-]+", "_", value, flags=re.UNICODE).strip("._")
    return cleaned or "未命名"


def build_tasks(root: Path, config: dict[str, Any]) -> tuple[list[RenderTask], list[list[Path]]]:
    audio, hooks, body_groups = discover(root)
    validate_inputs(audio, hooks, body_groups)
    tasks: list[RenderTask] = []
    index = 1
    for audio_path in audio:
        group_dir = root / "outputs" / safe_name(audio_path.stem)
        for hook_number, hook_path in enumerate(hooks, start=1):
            output = group_dir / f"{hook_number:02d}_{safe_name(hook_path.stem)}.mp4"
            tasks.append(
                RenderTask(
                    index=index,
                    audio=audio_path,
                    hook=hook_path,
                    output=output,
                    seed=stable_seed(int(config["random_seed"]), audio_path, hook_path),
                )
            )
            index += 1
    return tasks, body_groups


def init_project(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for folder in [
        root / "inputs" / "audio",
        root / "inputs" / "hooks",
        root / "inputs" / "body" / "01",
        root / "inputs" / "body" / "02",
        root / "inputs" / "body" / "03",
        root / "outputs",
        root / "work",
    ]:
        folder.mkdir(parents=True, exist_ok=True)
    config_path = root / "config.json"
    if not config_path.exists():
        config_path.write_text(
            json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    script = shlex.quote(str(Path(__file__).resolve()))
    launchers = {
        "1_检查素材.command": (
            f"python3 {script} plan \"$PWD\"\n"
        ),
        "2_生成一条样片.command": (
            f"python3 {script} render \"$PWD\" --limit 1\n"
        ),
        "3_批量生成并质检.command": (
            f"python3 {script} render \"$PWD\" --resume && "
            f"python3 {script} verify \"$PWD\" --preview\n"
        ),
    }
    for name, action in launchers.items():
        launcher = root / name
        launcher.write_text(
            "#!/bin/zsh\n"
            "cd \"$(dirname \"$0\")\"\n"
            f"{action}"
            "status=$?\n"
            "echo\n"
            "if [ $status -eq 0 ]; then\n"
            "  echo \"操作完成。\"\n"
            "else\n"
            "  echo \"操作没有完成，请查看上面的错误提示。\"\n"
            "fi\n"
            "read -r \"?按回车键关闭窗口...\"\n"
            "exit $status\n",
            encoding="utf-8",
        )
        launcher.chmod(0o755)
    print(f"已创建剪辑任务：{root}")
    print("下一步：把素材放进 inputs 对应文件夹，然后双击“1_检查素材.command”。")


def plan_project(root: Path) -> None:
    config = load_config(root)
    tasks, body_groups = build_tasks(root, config)
    audio = sorted({task.audio for task in tasks}, key=lambda p: natural_key(p.name))
    hooks = sorted({task.hook for task in tasks}, key=lambda p: natural_key(p.name))
    plan = {
        "project": str(root),
        "audio_count": len(audio),
        "hook_count": len(hooks),
        "body_group_count": len(body_groups),
        "body_candidates_per_group": [len(group) for group in body_groups],
        "output_count": len(tasks),
        "formula": f"{len(audio)} 条音频 × {len(hooks)} 个开头 = {len(tasks)} 条成片",
        "outputs": [str(task.output.relative_to(root)) for task in tasks],
    }
    work = root / "work"
    work.mkdir(parents=True, exist_ok=True)
    (work / "plan.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(plan, ensure_ascii=False, indent=2))


def choose_segments(
    task: RenderTask, body_groups: list[list[Path]], config: dict[str, Any]
) -> tuple[float, list[dict[str, Any]]]:
    audio_duration = probe(task.audio).duration
    hook_info = probe(task.hook)
    rng = random.Random(task.seed)
    segments: list[dict[str, Any]] = []
    remaining = audio_duration

    hook_output = min(float(config["hook_seconds"]), hook_info.duration, remaining)
    if hook_output > 0.04:
        segments.append(
            {
                "path": task.hook,
                "start": 0.0,
                "source_duration": hook_output,
                "speed": 1.0,
                "output_duration": hook_output,
                "role": "hook",
            }
        )
        remaining -= hook_output

    group_index = 0
    safety = 0
    while remaining > 0.025:
        safety += 1
        if safety > 10000:
            raise PipelineError("素材规划异常：生成的片段数量过多。")
        group = body_groups[group_index % len(body_groups)]
        source = rng.choice(group)
        info = probe(source)
        speed = rng.uniform(float(config["speed_min"]), float(config["speed_max"]))
        maximum_output = info.duration / speed
        output_duration = min(float(config["body_segment_seconds"]), maximum_output, remaining)
        if output_duration <= 0.025:
            raise PipelineError(f"主体素材太短：{source.name}")
        source_duration = output_duration * speed
        latest_start = max(0.0, info.duration - source_duration)
        start = rng.uniform(0.0, latest_start) if latest_start > 0.001 else 0.0
        segments.append(
            {
                "path": source,
                "start": start,
                "source_duration": source_duration,
                "speed": speed,
                "output_duration": output_duration,
                "role": f"body-{group_index % len(body_groups) + 1:02d}",
            }
        )
        remaining -= output_duration
        group_index += 1
    return audio_duration, segments


def output_is_valid(path: Path, task: RenderTask, config: dict[str, Any]) -> bool:
    if not path.exists() or path.stat().st_size == 0:
        return False
    try:
        info = probe(path)
        target = probe(task.audio)
    except PipelineError:
        return False
    return (
        info.has_video
        and info.has_audio
        and info.width == int(config["width"])
        and info.height == int(config["height"])
        and abs(info.duration - target.duration) <= float(config["duration_tolerance_seconds"])
    )


def render_one(
    task: RenderTask,
    body_groups: list[list[Path]],
    config: dict[str, Any],
    resume: bool,
) -> dict[str, Any]:
    if resume and output_is_valid(task.output, task, config):
        return {
            "index": task.index,
            "status": "skipped",
            "output": str(task.output),
            "audio": str(task.audio),
            "hook": str(task.hook),
            "seed": task.seed,
            "segments": [],
        }

    ffmpeg, _ = require_tools()
    target_duration, segments = choose_segments(task, body_groups, config)
    task.output.parent.mkdir(parents=True, exist_ok=True)
    command: list[str] = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
    for segment in segments:
        command.extend(["-i", str(segment["path"])])
    audio_input_index = len(segments)
    command.extend(["-i", str(task.audio)])

    filters: list[str] = []
    labels: list[str] = []
    width = int(config["width"])
    height = int(config["height"])
    fps = int(config["fps"])
    for index, segment in enumerate(segments):
        label = f"v{index}"
        labels.append(f"[{label}]")
        filters.append(
            f"[{index}:v:0]"
            f"trim=start={segment['start']:.6f}:duration={segment['source_duration']:.6f},"
            f"setpts=(PTS-STARTPTS)/{segment['speed']:.8f},"
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},fps={fps},setsar=1,format=yuv420p"
            f"[{label}]"
        )
    filters.append(
        "".join(labels)
        + f"concat=n={len(labels)}:v=1:a=0,"
        + f"trim=duration={target_duration:.6f},setpts=PTS-STARTPTS[vout]"
    )
    filters.append(
        f"[{audio_input_index}:a:0]"
        f"atrim=duration={target_duration:.6f},asetpts=PTS-STARTPTS[aout]"
    )

    temporary = task.output.with_suffix(".rendering.mp4")
    command.extend(
        [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            str(config["video_codec"]),
            "-preset",
            str(config["preset"]),
            "-crf",
            str(config["crf"]),
            "-c:a",
            "aac",
            "-b:a",
            str(config["audio_bitrate"]),
            "-movflags",
            "+faststart",
            "-t",
            f"{target_duration:.6f}",
            str(temporary),
        ]
    )
    result = run(command)
    if result.returncode != 0:
        if temporary.exists():
            temporary.unlink()
        message = (result.stderr or "").strip().splitlines()
        raise PipelineError(message[-1] if message else "FFmpeg 渲染失败。")
    os.replace(temporary, task.output)
    if not output_is_valid(task.output, task, config):
        raise PipelineError("文件已生成，但基础质检未通过。")
    return {
        "index": task.index,
        "status": "rendered",
        "output": str(task.output),
        "audio": str(task.audio),
        "hook": str(task.hook),
        "seed": task.seed,
        "duration": target_duration,
        "segments": [
            {
                **segment,
                "path": str(segment["path"]),
            }
            for segment in segments
        ],
    }


def write_manifest(root: Path, results: list[dict[str, Any]]) -> None:
    work = root / "work"
    work.mkdir(parents=True, exist_ok=True)
    with (work / "render_manifest.jsonl").open("w", encoding="utf-8") as handle:
        for item in sorted(results, key=lambda row: row["index"]):
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")


def render_project(root: Path, limit: int | None, resume: bool) -> None:
    config = load_config(root)
    tasks, body_groups = build_tasks(root, config)
    if limit is not None:
        tasks = tasks[:limit]
    print(f"准备生成 {len(tasks)} 条视频。源文件不会被修改。")
    results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    workers = max(1, int(config["workers"]))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        future_map = {
            executor.submit(render_one, task, body_groups, config, resume): task for task in tasks
        }
        finished = 0
        for future in concurrent.futures.as_completed(future_map):
            task = future_map[future]
            finished += 1
            try:
                result = future.result()
                results.append(result)
                print(f"[{finished}/{len(tasks)}] {result['status']}: {task.output.name}")
            except Exception as exc:
                failure = {
                    "index": task.index,
                    "status": "failed",
                    "output": str(task.output),
                    "error": str(exc),
                }
                failures.append(failure)
                results.append(failure)
                print(f"[{finished}/{len(tasks)}] 失败: {task.output.name} — {exc}", file=sys.stderr)
    write_manifest(root, results)
    if failures:
        raise PipelineError(f"有 {len(failures)} 条失败；详情见 work/render_manifest.jsonl。")
    print(f"完成：{len(results)} 条。输出目录：{root / 'outputs'}")


def expected_task_by_output(tasks: Iterable[RenderTask]) -> dict[Path, RenderTask]:
    return {task.output.resolve(): task for task in tasks}


def verify_project(root: Path, make_preview: bool) -> dict[str, Any]:
    config = load_config(root)
    tasks, _ = build_tasks(root, config)
    expected = expected_task_by_output(tasks)
    output_files = sorted(
        [p for p in (root / "outputs").glob("*/*.mp4") if p.is_file()],
        key=lambda p: natural_key(str(p)),
    )
    rows: list[dict[str, Any]] = []
    failed = 0
    tolerance = float(config["duration_tolerance_seconds"])
    for path in output_files:
        task = expected.get(path.resolve())
        problems: list[str] = []
        try:
            info = probe(path)
            if not info.has_video:
                problems.append("缺少画面")
            if not info.has_audio:
                problems.append("缺少音轨")
            if info.width != int(config["width"]) or info.height != int(config["height"]):
                problems.append(f"尺寸错误 {info.width}x{info.height}")
            target_duration = probe(task.audio).duration if task else None
            difference = abs(info.duration - target_duration) if target_duration is not None else None
            if difference is not None and difference > tolerance:
                problems.append(f"时长误差 {difference:.3f}s")
        except Exception as exc:
            info = None
            target_duration = None
            difference = None
            problems.append(str(exc))
        if problems:
            failed += 1
        rows.append(
            {
                "file": str(path.relative_to(root)),
                "passed": not problems,
                "problems": "；".join(problems),
                "width": info.width if info else None,
                "height": info.height if info else None,
                "duration": round(info.duration, 3) if info else None,
                "target_duration": round(target_duration, 3) if target_duration else None,
                "duration_difference": round(difference, 3) if difference is not None else None,
            }
        )

    missing = [str(path.relative_to(root)) for path in expected if not path.exists()]
    unexpected = [
        str(path.relative_to(root)) for path in output_files if path.resolve() not in expected
    ]
    passed = not missing and not unexpected and failed == 0 and len(output_files) == len(tasks)
    report = {
        "passed": passed,
        "expected_count": len(tasks),
        "actual_count": len(output_files),
        "passed_file_count": len(rows) - failed,
        "failed_file_count": failed,
        "missing_files": missing,
        "unexpected_files": unexpected,
        "resolution": f"{config['width']}x{config['height']}",
        "duration_tolerance_seconds": tolerance,
        "files": rows,
    }
    outputs = root / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)
    (outputs / "质检报告.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    with (outputs / "总清单.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "file",
                "passed",
                "problems",
                "width",
                "height",
                "duration",
                "target_duration",
                "duration_difference",
            ],
        )
        writer.writeheader()
        writer.writerows(rows)
    if make_preview and output_files:
        create_preview(root, output_files)
        report["preview"] = str(outputs / "总预览图.jpg")
    print(json.dumps({k: v for k, v in report.items() if k != "files"}, ensure_ascii=False, indent=2))
    if not passed:
        raise PipelineError("质检未全部通过，请查看 outputs/质检报告.json。")
    return report


def create_preview(root: Path, videos: list[Path]) -> None:
    ffmpeg, _ = require_tools()
    preview_path = root / "outputs" / "总预览图.jpg"
    with tempfile.TemporaryDirectory(prefix="video-remix-preview-") as temporary_dir:
        temporary = Path(temporary_dir)
        for index, video in enumerate(videos, start=1):
            info = probe(video)
            timestamp = min(1.0, info.duration * 0.25)
            thumbnail = temporary / f"{index:04d}.jpg"
            result = run(
                [
                    ffmpeg,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{timestamp:.3f}",
                    "-i",
                    str(video),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=240:426:force_original_aspect_ratio=increase,crop=240:426",
                    str(thumbnail),
                ]
            )
            if result.returncode != 0:
                raise PipelineError(f"生成预览帧失败：{video.name}")
        columns = min(10, max(1, math.ceil(math.sqrt(len(videos)))))
        rows = math.ceil(len(videos) / columns)
        result = run(
            [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-framerate",
                "1",
                "-i",
                str(temporary / "%04d.jpg"),
                "-frames:v",
                "1",
                "-vf",
                f"tile={columns}x{rows}:padding=4:margin=4:color=black",
                str(preview_path),
            ]
        )
        if result.returncode != 0:
            raise PipelineError("生成总预览图失败。")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="批量组合开头、主体素材和音频，生成竖屏视频并自动质检。"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "plan"):
        command = subparsers.add_parser(name)
        command.add_argument("project", type=Path)
    render = subparsers.add_parser("render")
    render.add_argument("project", type=Path)
    render.add_argument("--limit", type=int)
    render.add_argument("--resume", action="store_true")
    verify = subparsers.add_parser("verify")
    verify.add_argument("project", type=Path)
    verify.add_argument("--preview", action="store_true")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    root = args.project.expanduser().resolve()
    try:
        if args.command == "init":
            init_project(root)
        elif args.command == "plan":
            plan_project(root)
        elif args.command == "render":
            render_project(root, args.limit, args.resume)
        elif args.command == "verify":
            verify_project(root, args.preview)
        else:
            parser.error("未知命令")
    except (PipelineError, json.JSONDecodeError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
