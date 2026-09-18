#!/usr/bin/env python3
"""Small structural validator shared by the project Skills."""

import re
import sys
from pathlib import Path


def fail(message: str) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(1)


def contained(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        fail(f"invalid UTF-8: {path}")
    except OSError:
        fail(f"unable to read: {path}")


def frontmatter(path: Path) -> dict[str, str]:
    lines = read_text(path).splitlines()
    if len(lines) < 3 or lines[0] != "---":
        fail(f"missing frontmatter: {path}")
    try:
        end = lines.index("---", 1)
    except ValueError:
        fail(f"missing frontmatter: {path}")
    fields = {}
    for line in lines[1:end]:
        key, separator, value = line.partition(":")
        if not separator or not key or not value.strip():
            fail(f"invalid frontmatter: {path}")
        if key in fields:
            fail(f"duplicate frontmatter key: {key} in {path}")
        fields[key] = value.strip().strip('"')
    return fields


def validate_links(path: Path, skill_dir: Path) -> None:
    for link in re.findall(r"\]\(([^)]+)\)", read_text(path)):
        if "://" in link or link.startswith(("#", "mailto:")):
            continue
        target = (path.parent / link.split("#", 1)[0]).resolve()
        if not contained(target, skill_dir) or not target.is_file():
            fail(f"broken relative link: {link} in {path}")


def validate_agent(path: Path) -> None:
    lines = read_text(path).splitlines()
    required = {"display_name", "short_description", "default_prompt"}
    if not lines or lines[0] != "interface:":
        fail(f"invalid agents/openai.yaml: {path}")
    fields = {}
    for line in lines[1:]:
        if not line.strip():
            continue
        if not line.startswith("  ") or line.startswith("   "):
            fail(f"invalid agents/openai.yaml: {path}")
        key, separator, value = line[2:].partition(":")
        value = value.strip()
        if (
            not separator
            or key not in required
            or key in fields
            or "\\" in value
            or re.fullmatch(r'"[^"\r\n]+"', value) is None
        ):
            fail(f"invalid agents/openai.yaml: {path}")
        fields[key] = value[1:-1]
    if set(fields) != required or not all(fields.values()):
        fail(f"invalid agents/openai.yaml: {path}")


def validate(skill_dir: Path) -> None:
    skills_dir = Path(__file__).resolve().parents[2]
    skill_dir = skill_dir.resolve()
    if not contained(skill_dir, skills_dir) or not skill_dir.is_dir():
        fail(f"skill directory is missing or outside skills: {skill_dir}")

    skill = skill_dir / "SKILL.md"
    agent = skill_dir / "agents" / "openai.yaml"
    references = skill_dir / "references"
    for path in (skill, agent):
        if not path.is_file() or not path.read_bytes().strip():
            fail(f"missing or empty required file: {path}")
    if not references.is_dir():
        fail(f"missing references directory: {references}")
    for path in skill_dir.rglob("*"):
        if path.is_symlink() and not contained(path, skill_dir):
            fail(f"symlink escapes skill root: {path}")
        if path.is_file() and not path.read_bytes():
            fail(f"empty file: {path}")

    metadata = frontmatter(skill)
    if metadata.get("name") != skill_dir.name:
        fail(f"frontmatter name must match directory: {skill}")
    description = metadata.get("description", "")
    if "Use when" not in description or len(description) > 500:
        fail(f"frontmatter description must be a concise Use when trigger: {skill}")

    validate_agent(agent)

    for path in skill_dir.rglob("*.md"):
        validate_links(path, skill_dir)


def main() -> None:
    if len(sys.argv) != 2:
        fail("usage: quick_validate.py <skill-dir>")
    validate(Path(sys.argv[1]))
    print(f"valid: {Path(sys.argv[1]).resolve()}")


if __name__ == "__main__":
    main()
