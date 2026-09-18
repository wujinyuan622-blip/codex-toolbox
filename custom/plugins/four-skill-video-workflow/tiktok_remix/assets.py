"""Job-local asset manifest helpers."""

import os
from pathlib import Path

from .framework import sha256_path


def build_asset_manifest(job_dir: Path, paths: list[Path], *, metadata=None) -> dict:
    """Describe current regular files without allowing assets to escape the Job."""
    lexical_root = Path(job_dir).absolute()
    root = lexical_root.resolve()
    metadata = metadata or {}
    assets = []
    seen = set()
    for index, value in enumerate(paths, 1):
        path = Path(value)
        lexical = path.absolute() if path.is_absolute() else lexical_root / path
        try:
            relative_lexical = lexical.relative_to(lexical_root)
            cursor = lexical_root
        except ValueError:
            try:
                relative_lexical = lexical.relative_to(root)
                cursor = root
            except ValueError as error:
                raise ValueError(f"asset outside job: {path}") from error
        for part in relative_lexical.parts[:-1]:
            cursor /= part
            if cursor.is_symlink():
                raise ValueError(f"asset parent symlink: {path}")
        resolved = path.resolve()
        if os.path.commonpath((str(root), str(resolved))) != str(root):
            raise ValueError(f"asset outside job: {path}")
        if not resolved.is_file() or path.is_symlink():
            raise ValueError(f"asset is not a regular file: {path}")
        relative = resolved.relative_to(root).as_posix()
        if relative in seen:
            raise ValueError(f"duplicate asset: {relative}")
        seen.add(relative)
        details = dict(metadata.get(value, metadata.get(path, {})))
        digest = sha256_path(resolved)
        if details.get("sha256") not in (None, digest):
            raise ValueError(f"asset hash mismatch: {relative}")
        details.pop("file", None)
        details["sha256"] = digest
        details.setdefault("asset_id", f"asset_{index:03d}")
        details.setdefault("kind", "file")
        assets.append({**details, "file": relative, "size_bytes": resolved.stat().st_size})
    return {"version": "1.0", "assets": assets}
