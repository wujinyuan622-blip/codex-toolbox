import json
import os
import subprocess
import tempfile
from pathlib import Path


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            descriptor = -1
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, payload: dict) -> None:
    atomic_write_text(path, json.dumps(payload, indent=2) + "\n")


def validate_video_file(path: Path) -> dict:
    """Validate a real decodable video stream; container metadata alone is insufficient."""
    probed = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "json", str(path),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if probed.returncode:
        raise ValueError(probed.stderr.strip() or "ffprobe failed")
    try:
        streams = json.loads(probed.stdout)["streams"]
        width = streams[0]["width"]
        height = streams[0]["height"]
    except (IndexError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise ValueError("video stream dimensions not found") from error
    if (
        not isinstance(width, int)
        or isinstance(width, bool)
        or width <= 0
        or not isinstance(height, int)
        or isinstance(height, bool)
        or height <= 0
    ):
        raise ValueError("invalid video stream dimensions")
    decoded = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0",
            "-frames:v", "1", "-f", "null", "-",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if decoded.returncode:
        raise ValueError(decoded.stderr.strip() or "video frame decode failed")
    return {"width": width, "height": height}
