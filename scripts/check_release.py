"""Check the distributable files without reading local runtime directories."""
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
DIRECTORIES = ('.github', 'docs', 'examples', 'scripts', 'standalone_workbench', 'standalone_workbench_tests')
ROOT_FILES = ('README.md', 'pyproject.toml', '.gitignore', '.gitattributes', 'AGENTS.md',
              'CONTRIBUTING.md', 'SECURITY.md', 'THIRD_PARTY.md', 'SOURCE.md', 'LICENSE')
SKIP = {'__pycache__', '.pytest_cache'}
PRIVATE_SUFFIXES = {'.db', '.sqlite', '.sqlite3', '.log', '.pem', '.key', '.pfx', '.p12', '.zip'}
PATTERNS = {
    'user_home': re.compile(r'[A-Za-z]:[/\\]Users[/\\][^/\\\s]+|/(?:Users|home)/[a-z][a-z0-9_.-]+/', re.I),
    'private_key': re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'),
    'github_token': re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{60,})\b'),
    'api_key': re.compile(r'\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{32,}\b'),
    'aws_access_key': re.compile(r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b'),
}


def release_files():
    files = [ROOT/name for name in ROOT_FILES if (ROOT/name).exists()]
    for name in DIRECTORIES:
        folder = ROOT/name
        for file in folder.rglob('*'):
            if not any(part in SKIP for part in file.relative_to(ROOT).parts) and file.is_file():
                files.append(file)
    return sorted(set(files))


def inspect():
    findings = []
    files = release_files()
    for file in files:
        name = file.relative_to(ROOT).as_posix()
        if not file.resolve().is_relative_to(ROOT) or file.is_symlink():
            findings.append({'file': name, 'kind': 'external_or_symbolic_path'})
            continue
        if file.suffix.lower() in PRIVATE_SUFFIXES or file.name.startswith('.env'):
            findings.append({'file': name, 'kind': 'runtime_or_private_file'})
        content = file.read_bytes()
        if len(content) > 5 * 1024 * 1024:
            findings.append({'file': name, 'kind': 'large_file'})
        if file.suffix.lower() in {'.png', '.jpg', '.jpeg'}:
            continue
        try:
            source = content.decode('utf-8')
        except UnicodeDecodeError:
            findings.append({'file': name, 'kind': 'unexpected_binary'})
            continue
        for kind, pattern in PATTERNS.items():
            for match in pattern.finditer(source):
                findings.append({'file': name, 'line': source.count('\n', 0, match.start())+1, 'kind': kind})
        if file.suffix.lower() == '.md':
            for target in re.findall(r'\]\(([^)]+)\)', source):
                path = target.split('#', 1)[0]
                if path and '://' not in path and not path.startswith('mailto:') and not (file.parent/path).is_file():
                    findings.append({'file': name, 'kind': 'broken_local_link', 'target': path})
    return {'files_checked': len(files), 'findings': findings,
            'license': 'present' if (ROOT/'LICENSE').is_file() else 'pending_maintainer_decision',
            'scope': 'release file allowlist; pattern scan plus separate screenshot review'}


if __name__ == '__main__':
    report = inspect()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(1 if report['findings'] else 0)
