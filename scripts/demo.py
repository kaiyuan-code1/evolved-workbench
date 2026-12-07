"""Create a public sample through the CLI, then serve its local workbench."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / 'examples/task-board'
DEMO = ROOT / '.demo'
PROJECT = 'task-board'
SPEC = 'DEMO-001'


def run(args, directory, env):
    result = subprocess.run(args, cwd=directory, env=env, capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.decode('utf-8', errors='replace'))
    return result.stdout.decode('utf-8').strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--seed-only', action='store_true', help='Prepare the sample and exit')
    args = parser.parse_args()
    project = DEMO / 'project'
    store = DEMO / 'state'
    project.mkdir(parents=True, exist_ok=True)
    if project.is_symlink() or DEMO.is_symlink():
        raise RuntimeError('The demo directory must be local to this checkout')
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(('GIT_', 'PYTHON'))}
    env.update(PYTHONUTF8='1', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
    files = ['request.md', 'prd.md', 'requirements.json']
    for name in files:
        destination = project / name
        content = (SAMPLE / name).read_bytes()
        if destination.exists() and destination.read_bytes() != content:
            raise RuntimeError(f'Demo file has local changes. Keep them and use your own project registration: {name}')
        destination.write_bytes(content)
    if not (project / '.git').exists():
        run(['git', 'init', '--quiet', '--initial-branch=main'], project, env)
    run(['git', 'add', '--', *files], project, env)
    head = subprocess.run(['git', 'rev-parse', '--verify', 'HEAD'], cwd=project, env=env, capture_output=True)
    if head.returncode:
        run(['git', '-c', 'user.name=Workbench Demo', '-c', 'user.email=demo@example.invalid',
             'commit', '--quiet', '-m', 'Create public task-board requirements'], project, env)
    command = [sys.executable, '-B', '-X', 'utf8', '-m', 'standalone_workbench', '--store', str(store)]

    def call(body):
        result = subprocess.run([*command, 'call', '-'], cwd=ROOT, env=env,
                                input=json.dumps(body, ensure_ascii=False).encode('utf-8'), capture_output=True)
        if result.returncode:
            raise RuntimeError((result.stdout+result.stderr).decode('utf-8', errors='replace'))
        return json.loads(result.stdout)

    def ref(name):
        return {'project': PROJECT, 'path': name, 'sha256': sha256((project/name).read_bytes()).hexdigest()}

    call({'action': 'register', 'project': PROJECT, 'request_id': 'demo-register-v1',
          'data': {'name': '示例任务板', 'repo': str(project)}})
    requirements = json.loads((project/'requirements.json').read_text(encoding='utf-8'))
    requirements['prd'] = ref(requirements['prd'])
    requirements['sources'] = {key: ref(name) for key, name in requirements['sources'].items()}
    call({'action': 'record', 'project': PROJECT, 'spec': SPEC, 'kind': 'requirements',
          'request_id': 'demo-requirements-v1', 'data': requirements})
    print(json.dumps({'project': PROJECT, 'spec': SPEC, 'store': str(store),
                      'sample': True, 'stage': 'requirements'}, ensure_ascii=False), flush=True)
    if args.seed_only:
        return 0
    try:
        return subprocess.call([*command, 'preview', '--port', str(args.port)], cwd=ROOT, env=env)
    except KeyboardInterrupt:
        return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(2)
