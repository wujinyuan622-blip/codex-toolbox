"""Build and verify the small whitelist-based V1 package."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _matches(path: Path, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(path.as_posix(), pattern) for pattern in patterns)


def build_release(source: Path, destination: Path, manifest_path: Path | None = None) -> dict:
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if destination == source or source in destination.parents:
        raise ValueError("release destination must be outside source")
    manifest_path = Path(manifest_path or source / "release/v1-manifest.json").resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("release destination must be empty")
    destination.mkdir(parents=True, exist_ok=True)
    files: set[Path] = set()
    for pattern in manifest["include"]:
        for candidate in source.glob(pattern):
            files.update(candidate.rglob("*")) if candidate.is_dir() else files.add(candidate)
    records = []
    for path in sorted(files):
        relative = path.relative_to(source)
        if not path.is_file() or path.is_symlink() or _matches(relative, manifest.get("exclude", [])):
            continue
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        records.append({"path": relative.as_posix(), "sha256": _sha256(target)})
    receipt = {
        "version": "1.0", "release_id": manifest["release_id"],
        "file_count": len(records), "files": records,
    }
    (destination / "release-receipt.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    return receipt


def validate_release(package: Path) -> dict:
    package = Path(package).resolve()
    receipt = json.loads((package / "release-receipt.json").read_text(encoding="utf-8"))
    items = receipt.get("files", [])
    if not isinstance(items, list) or receipt.get("file_count") != len(items):
        raise ValueError("invalid release receipt")
    paths = [item.get("path") for item in items if isinstance(item, dict)]
    if len(paths) != len(items) or len(paths) != len(set(paths)) or any(
        not isinstance(value, str) or not value or value.startswith("/") or "\\" in value
        or any(part in {"", ".", ".."} for part in value.split("/"))
        for value in paths
    ):
        raise ValueError("unsafe release receipt path")
    expected = set(paths)
    actual = {
        path.relative_to(package).as_posix()
        for path in package.rglob("*")
        if path.is_file() and path != package / "release-receipt.json"
    }
    if actual != expected:
        extra, missing = sorted(actual - expected), sorted(expected - actual)
        detail = extra[0] if extra else missing[0]
        raise ValueError(f"{'untracked release file' if extra else 'missing release file'}: {detail}")
    for item in items:
        path = package / item["path"]
        if path.is_symlink() or not path.is_file() or _sha256(path) != item["sha256"]:
            raise ValueError(f"release file changed: {item['path']}")
        if path.suffix.lower() in {".json", ".md", ".py", ".txt", ".yaml", ".yml"}:
            text = path.read_text(encoding="utf-8", errors="ignore")
            if re.search(r"/Users/[^/\s]+/(?:Documents|Desktop|Downloads|Movies|Pictures)/", text):
                raise ValueError(f"private absolute path: {item['path']}")
    return {"status": "passed", "file_count": len(items)}


def build_marketplace_bundle(source: Path, destination: Path, archive: Path | None = None) -> dict:
    """Build one installable local marketplace and optionally a clean ZIP."""
    source, destination = Path(source).resolve(), Path(destination).resolve()
    archive = Path(archive).resolve() if archive else None
    if archive and (archive == destination or destination in archive.parents):
        raise ValueError("archive must be outside marketplace destination")
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("marketplace destination must be empty")
    plugin = destination / "plugins/four-skill-video-workflow"
    build_release(source, plugin)
    manifest = json.loads((plugin / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
    marketplace = {
        "name": "linyuan-remix",
        "interface": {"displayName": manifest["interface"]["displayName"]},
        "plugins": [{
            "name": "four-skill-video-workflow",
            "source": {"source": "local", "path": "./plugins/four-skill-video-workflow"},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
            "category": "Productivity",
        }],
    }
    path = destination / ".agents/plugins/marketplace.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(marketplace, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report = validate_marketplace_bundle(destination)
    if archive:
        archive.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for file in sorted(path for path in destination.rglob("*") if path.is_file()):
                bundle.write(file, (Path(destination.name) / file.relative_to(destination)).as_posix())
        report["archive"] = validate_release_zip(archive)
    return report


def validate_marketplace_bundle(bundle: Path) -> dict:
    bundle = Path(bundle).resolve()
    marketplace = json.loads(
        (bundle / ".agents/plugins/marketplace.json").read_text(encoding="utf-8")
    )
    plugins = marketplace.get("plugins", [])
    if len(plugins) != 1 or plugins[0].get("name") != "four-skill-video-workflow":
        raise ValueError("marketplace must contain four-skill-video-workflow")
    entry = plugins[0]
    if entry.get("source") != {"source": "local", "path": "./plugins/four-skill-video-workflow"}:
        raise ValueError("marketplace plugin source is invalid")
    if entry.get("policy") != {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}:
        raise ValueError("marketplace plugin policy is invalid")
    plugin = bundle / "plugins/four-skill-video-workflow"
    manifest = json.loads((plugin / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
    if manifest.get("name") != plugin.name or manifest.get("skills") != "./skills/":
        raise ValueError("plugin manifest does not match bundle directory")
    release = validate_release(plugin)
    return {"status": "passed", "file_count": release["file_count"] + 1}


def validate_release_zip(archive: Path) -> dict:
    archive = Path(archive).resolve()
    with zipfile.ZipFile(archive) as bundle:
        entries = bundle.infolist()
        names = [item.filename for item in entries]
        unsafe = [name for name in names if Path(name).is_absolute() or ".." in Path(name).parts or "\\" in name]
        metadata = [
            name for name in names
            if "__MACOSX" in Path(name).parts or Path(name).name.startswith("._")
            or Path(name).name == ".DS_Store"
        ]
        symlinks = [item.filename for item in entries if stat.S_ISLNK(item.external_attr >> 16)]
        if unsafe or metadata or symlinks or len(names) != len(set(names)):
            raise ValueError("release ZIP contains unsafe or platform metadata entries")
        with tempfile.TemporaryDirectory() as temporary:
            bundle.extractall(temporary)
            roots = [path for path in Path(temporary).iterdir() if path.is_dir()]
            if len(roots) != 1:
                raise ValueError("release ZIP must contain one top-level directory")
            validate_marketplace_bundle(roots[0])
        return {
            "status": "passed", "entry_count": len(entries),
            "utf8_entries": sum(bool(item.flag_bits & 0x800) for item in entries),
            "unsafe_entries": unsafe, "mac_metadata_entries": metadata,
        }
