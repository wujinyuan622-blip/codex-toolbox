"""Read-only checks for this dated toolbox snapshot; Python 3.11+, stdlib only."""

import ast
import csv
import hashlib
import json
from pathlib import Path
import re
import sys
import tomllib
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SKIP = {'.git', 'local', '__pycache__', '.pytest_cache'}
FORBIDDEN = {'auth.json', 'credentials.json', 'cookies.json', 'cookies.txt', '.env'}
SECRET_PATTERNS = {
    'private key': re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'),
    'GitHub token': re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b'),
    'API key': re.compile(r'\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{25,}|gsk_[A-Za-z0-9]{35,})\b'),
    'AWS access key': re.compile(r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b'),
    'credential in URL': re.compile(r'https?://[^\s/:<>]+:[^\s/@<>]+@'),
}


def check():
    errors = []
    files = [p for p in ROOT.rglob('*') if p.is_file() and not SKIP.intersection(p.relative_to(ROOT).parts)]
    for path in files:
        relative = path.relative_to(ROOT).as_posix()
        if path.is_symlink():
            errors.append(f'{relative}: symlink is not portable')
        if path.name in FORBIDDEN or path.suffix in {'.pem', '.key', '.p12', '.pfx', '.db', '.sqlite', '.sqlite3'}:
            errors.append(f'{relative}: forbidden credential/runtime filename')
        if path.stat().st_size >= 95 * 1024 * 1024:
            errors.append(f'{relative}: too large for ordinary Git upload')
        try:
            content = path.read_text(encoding='utf-8')
        except UnicodeError:
            continue
        try:
            if path.suffix == '.json':
                json.loads(content)
            elif path.suffix == '.toml':
                tomllib.loads(content)
            elif path.suffix == '.py':
                ast.parse(content, filename=relative)
        except (ValueError, SyntaxError) as exc:
            errors.append(f'{relative}: invalid {path.suffix} ({type(exc).__name__})')
        for label, pattern in SECRET_PATTERNS.items():
            if pattern.search(content):
                errors.append(f'{relative}: possible {label}; inspect locally, never print value')
        if '/Users/' + 'linyuan/' in content:
            errors.append(f'{relative}: original machine absolute path')
        # Archived source docs can refer to excluded previews and optional upstream
        # resources. Validate maintained toolbox guides separately from that archive.
        if path.suffix == '.md' and not relative.startswith('custom/'):
            prose = re.sub(r'```.*?```', '', content, flags=re.S)
            for match in re.finditer(r'\[[^\]\n]*\]\(([^)\n]+)\)', prose):
                target = match.group(1).strip().split(' "', 1)[0].strip('<>')
                parsed = urlsplit(target)
                if parsed.scheme or target.startswith('#'):
                    continue
                if parsed.path and not (path.parent / unquote(parsed.path)).exists():
                    errors.append(f'{relative}: missing relative link {target}')

    try:
        data = json.loads((ROOT / 'inventory/skills.json').read_text(encoding='utf-8'))
        skills = data['skills']
        if len(skills) != data['counts']['files']:
            errors.append(f'inventory/skills.json: declared count differs from snapshot entries, got {len(skills)}')
        if len({item['id'] for item in skills}) != len(skills):
            errors.append('inventory/skills.json: duplicate IDs')
        for item in skills:
            for field in ('name', 'source', 'install', 'dependencies', 'windows_status', 'verification'):
                if field not in item:
                    errors.append(f"{item['id']}: missing {field}")
        layout = json.loads((ROOT / 'inventory/ads-layout.json').read_text(encoding='utf-8'))
        seen = set()
        for entry in layout['files']:
            target = Path(entry['destination'])
            source = Path(entry['source'])
            if (target in seen or target.is_absolute() or source.is_absolute()
                    or '..' in (*target.parts, *source.parts)
                    or target.parts[0] not in {'ads', 'ads-amazon', 'ads-report', 'ads-validate'}
                    or not re.fullmatch(r'[a-f0-9]{64}', entry['sha256'])):
                errors.append('invalid or duplicate ads layout entry')
            seen.add(target)
        if len(seen) != 124:
            errors.append('ads layout does not match the selected 124-file snapshot')
        with (ROOT / 'inventory/agents.csv').open(newline='', encoding='utf-8-sig') as stream:
            agents = list(csv.DictReader(stream))
        if len(agents) != 270:
            errors.append(f'inventory/agents.csv: expected 270 snapshot entries, got {len(agents)}')
    except (OSError, KeyError, ValueError) as exc:
        errors.append(f'inventory read failed: {type(exc).__name__}')

    for skill in (ROOT / 'custom/skills').glob('*/SKILL.md'):
        if not skill.read_text(encoding='utf-8').startswith('---'):
            errors.append(f'{skill.relative_to(ROOT)}: missing Skill frontmatter')
    try:
        market_root = ROOT / 'custom'
        market = json.loads((market_root / '.agents/plugins/marketplace.json').read_text(encoding='utf-8'))
        for plugin in market['plugins']:
            source = (market_root / plugin['source']['path']).resolve()
            if not source.is_relative_to(market_root):
                errors.append('marketplace plugin path escapes custom root')
                continue
            manifest = json.loads((source / '.codex-plugin/plugin.json').read_text(encoding='utf-8'))
            if manifest['name'] != plugin['name']:
                errors.append('marketplace and plugin names disagree')
            for part in ('tiktok-script-builder', 'tiktok-material-standardizer', 'tiktok-audio-builder', 'tiktok-smart-remixer'):
                if not (source / 'skills' / part / 'SKILL.md').exists():
                    errors.append(f'plugin missing Skill: {part}')
    except (OSError, KeyError, ValueError) as exc:
        errors.append(f'custom marketplace read failed: {type(exc).__name__}')

    try:
        custom = ROOT / 'custom'
        checksums = custom / 'SHA256SUMS'
        listed = set()
        for line in checksums.read_text(encoding='utf-8').splitlines():
            digest, name = line.split('  ', 1)
            path = (custom / name).resolve()
            if not path.is_relative_to(custom) or not path.is_file():
                errors.append(f'custom checksum has invalid path: {name}')
                continue
            listed.add(name)
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                errors.append(f'custom checksum mismatch: {name}')
        actual = {p.relative_to(custom).as_posix() for p in files if p.is_relative_to(custom) and p != checksums}
        if listed != actual:
            errors.append('custom/SHA256SUMS does not cover exactly the archived files')
    except (OSError, ValueError) as exc:
        errors.append(f'custom checksum read failed: {type(exc).__name__}')

    if errors:
        print('\n'.join(errors))
        return 1
    print(f'PASS: {len(files)} files; {len(skills)} Skills; {len(agents)} Agents; JSON/TOML/Python syntax, guide links, marketplace, credential-pattern checks.')
    print('This is a static check, not a Windows runtime test or a complete secret scanner.')
    return 0


if __name__ == '__main__':
    sys.exit(check())
