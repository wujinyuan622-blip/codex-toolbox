import hashlib
import json
import math
import subprocess
from pathlib import Path
from typing import Optional

from tiktok_remix.framework import job_file, regular_file
from tiktok_remix.materials import require_binary


def _seconds(value: int) -> str:
    return f"{int(value) / 1_000_000:.6f}"


def _verified_source(path: Path, item: dict, source_id: str, source_fingerprint: Optional[str]) -> Path:
    try:
        path = regular_file(path, source_id).resolve()
    except ValueError as error:
        raise RuntimeError(f"source integrity mismatch: {source_id}") from error
    digest = _sha256(path)
    if path.stat().st_size != item.get("size_bytes") or digest != item.get("sha256"):
        raise RuntimeError(f"source integrity mismatch: {source_id}")
    if source_fingerprint is not None and digest != source_fingerprint:
        raise RuntimeError(f"source provenance mismatch: {source_id}")
    return path


def _source_path(timeline_path: Path, source_id: str, source_fingerprint: Optional[str] = None) -> Path:
    """Resolve only media registered by the formal source or audio-asset manifests."""
    for parent in timeline_path.parents:
        manifest_path = parent / "inputs" / "manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            matches = [
                item for item in manifest.get("sources", [])
                if item.get("source_id") == source_id
            ]
            if len(matches) == 1:
                candidate = Path(matches[0].get("original_path", ""))
                if not candidate.is_absolute():
                    raise RuntimeError(f"source integrity mismatch: {source_id}")
                return _verified_source(candidate, matches[0], source_id, source_fingerprint)

        asset_manifest_path = parent / "artifacts" / "05_assets_audio" / "asset_manifest.json"
        if asset_manifest_path.is_file():
            asset_manifest = json.loads(asset_manifest_path.read_text(encoding="utf-8"))
            matches = [
                item for item in asset_manifest.get("assets", [])
                if source_id in {item.get("asset_id"), item.get("file")}
            ]
            if len(matches) == 1:
                try:
                    candidate = job_file(parent, matches[0].get("file"))
                except ValueError as error:
                    raise RuntimeError(f"source integrity mismatch: {source_id}") from error
                return _verified_source(candidate, matches[0], source_id, source_fingerprint)
    raise RuntimeError(f"unregistered media: {source_id}")


def _segments(timeline: dict, kind: str) -> list[dict]:
    return sorted(
        (
            segment
            for track in timeline.get("tracks", [])
            if track.get("type") == kind
            for segment in track.get("segments", [])
        ),
        key=lambda segment: segment["timeline_range"]["start_us"],
    )


def _run(command: list[str]) -> None:
    try:
        subprocess.run(command, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as error:
        raise RuntimeError(error.stderr.strip() or "ffmpeg failed") from error


def _probe(output_path: Path) -> dict:
    require_binary("ffprobe")
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_entries",
                "format=duration:stream=codec_type,width,height,duration,sample_rate,channels", "-of", "json", str(output_path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(result.stdout)
    except (json.JSONDecodeError, subprocess.SubprocessError) as error:
        raise RuntimeError("undecodable media") from error


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_qc(output_path: Path, report: dict) -> None:
    path = output_path.with_name("qc.json")
    temporary = path.with_name("qc.json.tmp")
    try:
        temporary.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        path.unlink(missing_ok=True)
        raise


def build_mix_command(
    voice: Path,
    bgm: Path,
    sfx: Path,
    output: Path,
    plan: dict,
) -> list[str]:
    """Build a voice-primary FFmpeg mix without amix auto-normalization."""
    duration = _seconds(plan["duration_us"])
    sources = [(Path(voice), "voice", 1.0)]
    if bgm is not None:
        sources.append((Path(bgm), "bgm", float(plan.get("bgm_gain", 0.18))))
    if sfx is not None:
        sources.append((Path(sfx), "sfx", 1.0))
    inputs = [part for path, _, _ in sources for part in ("-i", str(path))]
    filters = []
    for index, (_, kind, gain) in enumerate(sources):
        chain = f"[{index}:a]atrim=end={duration},asetpts=PTS-STARTPTS"
        if kind == "voice":
            chain += f",loudnorm=I={float(plan.get('voice_lufs', -16.0))}:LRA=7:TP=-1.5"
        chain += f",volume={gain}[a{index}]"
        filters.append(chain)
    labels = "".join(f"[a{index}]" for index in range(len(sources)))
    filters.append(
        f"{labels}amix=inputs={len(sources)}:duration=longest:normalize=0,"
        f"atrim=end={duration},apad=whole_dur={duration}[aout]"
    )
    return [
        "ffmpeg", "-nostdin", "-v", "error", "-y", *inputs,
        "-filter_complex", ";".join(filters), "-map", "[aout]",
        "-c:a", "aac", "-b:a", "192k", str(output),
    ]


def build_sfx_stem_command(
    decisions: list[dict], assets: dict[str, Path], output: Path, duration_us: int,
) -> list[str]:
    """Build one sample-stable stem from persisted selected SFX decisions."""
    selected = sorted(
        (item for item in decisions if item.get("state") == "selected"),
        key=lambda item: (item["at_us"], item["decision_id"]),
    )
    if not selected or not isinstance(duration_us, int) or duration_us <= 0:
        raise ValueError("selected SFX decisions and duration are required")
    inputs, filters = [], []
    for index, item in enumerate(selected):
        try:
            asset = regular_file(Path(assets[item["asset_id"]]), "SFX preset asset")
            source_start = item["source_start_us"]
            clip_duration = item["duration_us"]
            at_us = item["at_us"]
            fade_in = item["fade_in_us"]
            fade_out = item["fade_out_us"]
            gain_db = float(item["gain_db"])
            if (
                source_start < 0 or clip_duration <= 0 or at_us < 0
                or at_us + clip_duration > duration_us
                or min(fade_in, fade_out) < 0 or fade_in + fade_out > clip_duration
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ValueError("invalid selected SFX decision") from None
        inputs.extend(["-i", str(asset)])
        chain = (
            f"[{index}:a]atrim=start={_seconds(source_start)}:duration={_seconds(clip_duration)},"
            f"asetpts=PTS-STARTPTS,volume={gain_db}dB"
        )
        if fade_in:
            chain += f",afade=t=in:st=0:d={_seconds(fade_in)}"
        if fade_out:
            chain += (
                f",afade=t=out:st={_seconds(clip_duration - fade_out)}:"
                f"d={_seconds(fade_out)}"
            )
        delay_samples = round(at_us * 48_000 / 1_000_000)
        filters.append(
            f"{chain},aformat=sample_rates=48000:channel_layouts=stereo,"
            f"adelay={delay_samples}S:all=1[s{index}]"
        )
    labels = "".join(f"[s{index}]" for index in range(len(selected)))
    duration = _seconds(duration_us)
    filters.append(
        f"{labels}amix=inputs={len(selected)}:duration=longest:normalize=0,"
        f"apad=whole_dur={duration},atrim=end={duration}[sout]"
    )
    return [
        "ffmpeg", "-nostdin", "-v", "error", "-y", *inputs,
        "-filter_complex", ";".join(filters), "-map", "[sout]",
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s24le", str(output),
    ]


def publish_preview(partial: Path, destination: Path, *, probe=_probe) -> dict:
    """Probe before atomic replacement so a failed candidate cannot erase the last preview."""
    report = probe(Path(partial))
    Path(destination).parent.mkdir(parents=True, exist_ok=True)
    Path(partial).replace(destination)
    return report


def inspect_media(
    path: Path,
    *,
    expected_duration_us: int = None,
    canvas: dict = None,
    require_video: bool = True,
    require_audio: bool = True,
) -> dict:
    """Inspect stream presence, canvas and duration for staged media."""
    probe = _probe(Path(path))
    streams = probe.get("streams", [])
    video = next((item for item in streams if item.get("codec_type") == "video"), None)
    audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
    if require_video and video is None:
        raise RuntimeError("missing video stream")
    if require_audio and audio is None:
        raise RuntimeError("missing audio stream")
    if canvas is not None and video is not None and (
        video.get("width"), video.get("height")
    ) != (canvas["width"], canvas["height"]):
        raise RuntimeError("wrong canvas")
    try:
        duration = float(probe["format"]["duration"])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError("undecodable media") from error
    drift_ms = None
    if expected_duration_us is not None:
        drift_ms = abs(duration - expected_duration_us / 1_000_000) * 1000
        if drift_ms > 250:
            raise RuntimeError(f"duration drift exceeds 250ms: {drift_ms:.0f}ms")
    return {
        "sha256": _sha256(Path(path)),
        "duration_seconds": duration,
        "duration_drift_ms": drift_ms,
        "width": video.get("width") if video else None,
        "height": video.get("height") if video else None,
        "has_video": video is not None,
        "has_audio": audio is not None,
    }


def inspect_loudness(path: Path) -> dict:
    """Measure integrated loudness and true peak without modifying media."""
    command = [
        "ffmpeg", "-nostdin", "-v", "info", "-i", str(path),
        "-af", "loudnorm=I=-16:LRA=7:TP=-1.5:print_format=json", "-f", "null", "-",
    ]
    try:
        result = subprocess.run(command, check=True, capture_output=True, text=True)
        start, end = result.stderr.rfind("{"), result.stderr.rfind("}")
        measured = json.loads(result.stderr[start:end + 1])
        return {
            "loudness_lufs": float(measured["input_i"]),
            "true_peak_db": float(measured["input_tp"]),
        }
    except (subprocess.SubprocessError, json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
        raise RuntimeError("loudness analysis failed") from error


def inspect_audio(path: Path, *, expected_duration_us: int) -> dict:
    media = inspect_media(
        path, expected_duration_us=expected_duration_us, require_video=False,
    )
    probe = _probe(Path(path))
    audio = next(
        (item for item in probe.get("streams", []) if item.get("codec_type") == "audio"),
        None,
    )
    try:
        sample_rate, channels = int(audio["sample_rate"]), int(audio["channels"])
    except (KeyError, TypeError, ValueError):
        raise RuntimeError("invalid audio stream") from None
    loudness = inspect_loudness(Path(path))
    if not all(math.isfinite(loudness[key]) for key in ("loudness_lufs", "true_peak_db")):
        raise RuntimeError("SFX loudness is not measurable")
    return {
        "status": "rendered", "sha256": media["sha256"],
        "duration_seconds": media["duration_seconds"],
        "duration_drift_ms": media["duration_drift_ms"],
        "sample_rate": sample_rate, "channels": channels,
        **loudness,
    }


def render_sfx_stem(
    decisions: list[dict], assets: dict[str, Path], output: Path, duration_us: int,
) -> dict:
    selected = [item for item in decisions if item.get("state") == "selected"]
    output = Path(output)
    if not selected:
        output.unlink(missing_ok=True)
        return {"status": "no_selected_events"}
    require_binary("ffmpeg")
    require_binary("ffprobe")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f"{output.stem}.tmp{output.suffix}")
    temporary.unlink(missing_ok=True)
    try:
        _run(build_sfx_stem_command(selected, assets, temporary, duration_us))
        report = inspect_audio(temporary, expected_duration_us=duration_us)
        temporary.replace(output)
        return report
    finally:
        temporary.unlink(missing_ok=True)


def _validated_video_segments(timeline: dict) -> list[dict]:
    segments = _segments(timeline, "video")
    if not segments:
        raise RuntimeError("timeline has no video segments")
    expected_start = 0
    for segment in segments:
        start = segment["timeline_range"]["start_us"]
        end = segment["timeline_range"]["end_us"]
        if end <= start:
            raise RuntimeError("video timeline segment duration must be positive")
        if start != expected_start:
            raise RuntimeError("video timeline segments overlap" if start < expected_start else "video timeline has a gap")
        if segment["source_range"]["end_us"] - segment["source_range"]["start_us"] != end - start:
            raise RuntimeError("source and timeline duration mismatch")
        expected_start = end
    if expected_start != timeline["duration_us"]:
        raise RuntimeError("video timeline does not end at duration_us")
    return segments


def render_anchor_cut(timeline_path: Path, output_path: Path) -> dict:
    """Render the video-only anchor cut; packaging remains a separate later track."""
    require_binary("ffmpeg")
    require_binary("ffprobe")
    timeline_path, output_path = Path(timeline_path), Path(output_path)
    timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
    segments = _validated_video_segments(timeline)
    width, height = timeline["canvas"]["width"], timeline["canvas"]["height"]
    fps = timeline.get("fps", 30)
    inputs, filters = [], []
    for index, segment in enumerate(segments):
        provenance = segment["provenance"]
        source = _source_path(timeline_path, provenance["source_id"], provenance.get("source_fingerprint"))
        duration = segment["timeline_range"]["end_us"] - segment["timeline_range"]["start_us"]
        if source.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
            inputs.extend(["-loop", "1", "-framerate", str(fps), "-t", _seconds(duration), "-i", str(source)])
        else:
            inputs.extend(["-i", str(source)])
        source_range = segment["source_range"]
        filters.append(
            f"[{index}:v]trim=start={_seconds(source_range['start_us'])}:end={_seconds(source_range['end_us'])},"
            f"setpts=PTS-STARTPTS,scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,fps={fps}[v{index}]"
        )
    labels = "".join(f"[v{index}]" for index in range(len(segments)))
    filters.append(f"{labels}concat=n={len(segments)}:v=1:a=0[vout]")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(f"{output_path.stem}.tmp{output_path.suffix}")
    temporary.unlink(missing_ok=True)
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-y", *inputs,
        "-filter_complex", ";".join(filters), "-map", "[vout]", "-an",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", str(fps),
        "-g", str(fps), "-keyint_min", str(fps), "-sc_threshold", "0",
        "-movflags", "+faststart", str(temporary),
    ]
    try:
        _run(command)
        report = inspect_media(
            temporary,
            expected_duration_us=timeline["duration_us"],
            canvas=timeline["canvas"],
            require_audio=False,
        )
        temporary.replace(output_path)
        return report
    finally:
        temporary.unlink(missing_ok=True)


def mix_audio(voice: Path, bgm: Path, sfx: Path, output: Path, plan: dict) -> dict:
    require_binary("ffmpeg")
    require_binary("ffprobe")
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f"{output.stem}.tmp{output.suffix}")
    temporary.unlink(missing_ok=True)
    try:
        _run(build_mix_command(voice, bgm, sfx, temporary, plan))
        report = inspect_media(
            temporary,
            expected_duration_us=plan["duration_us"],
            require_video=False,
        )
        temporary.replace(output)
        return report
    finally:
        temporary.unlink(missing_ok=True)


def _has_duplicate_hash(output_path: Path, digest: str) -> bool:
    versions_dir = output_path.parent.parent
    if not versions_dir.is_dir():
        return False
    for qc_path in versions_dir.glob("*/qc.json"):
        if qc_path.parent == output_path.parent:
            continue
        try:
            report = json.loads(qc_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if report.get("status") == "accepted" and report.get("sha256") == digest:
            return True
    return False


def inspect_output(timeline: dict, output_path: Path) -> dict:
    if not output_path.is_file():
        raise RuntimeError(f"missing media: {output_path}")
    probe = _probe(output_path)
    streams = probe.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    if video is None:
        raise RuntimeError("missing video stream")
    if audio is None:
        raise RuntimeError("missing audio stream")
    canvas = timeline["canvas"]
    width, height = video.get("width"), video.get("height")
    if (width, height) != (canvas["width"], canvas["height"]):
        raise RuntimeError(f"wrong canvas: {width}x{height}")
    try:
        duration = float(probe["format"]["duration"])
        video_duration = float(video["duration"])
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError("undecodable media") from error
    expected_duration = timeline["duration_us"] / 1_000_000
    drift_ms = abs(duration - expected_duration) * 1000
    if drift_ms > 250:
        raise RuntimeError(f"duration drift exceeds 250ms: {drift_ms:.0f}ms")
    if abs(video_duration - expected_duration) * 1000 > 250:
        raise RuntimeError("video duration drift exceeds 250ms")
    digest = _sha256(output_path)
    if _has_duplicate_hash(output_path, digest):
        raise RuntimeError("duplicate accepted output hash")
    report = {
        "status": "accepted",
        "sha256": digest,
        "width": width,
        "height": height,
        "duration_seconds": duration,
        "duration_drift_ms": drift_ms,
        "has_video": True,
        "has_audio": True,
    }
    return report


def render_timeline(timeline_path: Path, output_path: Path) -> None:
    require_binary("ffmpeg")
    require_binary("ffprobe")
    timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
    video_segments = _segments(timeline, "video")
    audio_segments = _segments(timeline, "voice") + _segments(timeline, "music")
    if not video_segments:
        raise RuntimeError("timeline has no video segments")
    if not audio_segments:
        raise RuntimeError("timeline has no voice or music segments")
    expected_start = 0
    for segment in video_segments:
        start = segment["timeline_range"]["start_us"]
        if segment["timeline_range"]["end_us"] <= start:
            raise RuntimeError("video timeline segment duration must be positive")
        if start != expected_start:
            raise RuntimeError(
                "video timeline segments overlap" if start < expected_start
                else "video timeline has a gap"
            )
        expected_start = segment["timeline_range"]["end_us"]
    if expected_start != timeline["duration_us"]:
        raise RuntimeError("video timeline does not end at duration_us")
    inputs: list[str] = []
    filters: list[str] = []
    canvas = timeline["canvas"]
    width, height = canvas["width"], canvas["height"]
    for index, segment in enumerate(video_segments):
        provenance = segment["provenance"]
        source = _source_path(timeline_path, provenance["source_id"], provenance.get("source_fingerprint"))
        inputs.extend(["-i", str(source)])
        source_range = segment["source_range"]
        timeline_range = segment["timeline_range"]
        if source_range["end_us"] - source_range["start_us"] != timeline_range["end_us"] - timeline_range["start_us"]:
            raise RuntimeError("source and timeline duration mismatch")
        next_start = (
            video_segments[index + 1]["timeline_range"]["start_us"]
            if index + 1 < len(video_segments)
            else timeline["duration_us"]
        )
        gap_us = next_start - timeline_range["end_us"]
        if gap_us < 0:
            raise RuntimeError("video timeline segments overlap")
        padding = []
        if index == 0 and timeline_range["start_us"]:
            padding.append(f"start_mode=clone:start_duration={_seconds(timeline_range['start_us'])}")
        if gap_us:
            padding.append(f"stop_mode=clone:stop_duration={_seconds(gap_us)}")
        pad_filter = f",tpad={':'.join(padding)}" if padding else ""
        filters.append(
            f"[{index}:v]trim=start={_seconds(source_range['start_us'])}:end={_seconds(source_range['end_us'])},"
            f"setpts=PTS-STARTPTS,scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1{pad_filter}[v{index}]"
        )
    video_labels = "".join(f"[v{index}]" for index in range(len(video_segments)))
    filters.append(f"{video_labels}concat=n={len(video_segments)}:v=1:a=0[vout]")
    audio_offset = len(video_segments)
    for index, segment in enumerate(audio_segments):
        provenance = segment["provenance"]
        source = _source_path(timeline_path, provenance["source_id"], provenance.get("source_fingerprint"))
        inputs.extend(["-i", str(source)])
        source_range = segment["source_range"]
        delay_ms = round(segment["timeline_range"]["start_us"] / 1000)
        filters.append(
            f"[{audio_offset + index}:a]atrim=start={_seconds(source_range['start_us'])}:end={_seconds(source_range['end_us'])},"
            f"asetpts=PTS-STARTPTS,volume={float(segment['volume'])},adelay={delay_ms}:all=1[a{index}]"
        )
    audio_labels = "".join(f"[a{index}]" for index in range(len(audio_segments)))
    target_seconds = _seconds(timeline["duration_us"])
    filters.append(
        f"{audio_labels}amix=inputs={len(audio_segments)}:duration=longest:normalize=0,atrim=end={target_seconds},"
        f"apad=whole_dur={target_seconds}[aout]"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(f"{output_path.stem}.tmp{output_path.suffix}")
    temporary.unlink(missing_ok=True)
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-y", *inputs, "-filter_complex", ";".join(filters),
        "-map", "[vout]", "-map", "[aout]", "-c:v", "libx264", "-c:a", "aac",
        "-movflags", "+faststart", str(temporary),
    ]
    try:
        _run(command)
        report = inspect_output(timeline, temporary)
        temporary.replace(output_path)
        _write_qc(output_path, report)
    finally:
        temporary.unlink(missing_ok=True)
