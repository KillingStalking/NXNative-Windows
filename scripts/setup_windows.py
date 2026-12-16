"""Install missing Windows builder dependencies and verify the resulting toolchain."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
WIN = ROOT / 'win'
sys.path.insert(0, str(ROOT))
from win import doctor

PACKAGES = {
    'python module lz4.block': 'lz4', 'python module capstone': 'capstone',
    'python module fontTools': 'fonttools', 'python module zbic': 'zbic',
    'python module PIL': 'pillow', 'python module unicorn': 'unicorn',
    'python zstd (compression.zstd / backports.zstd)': 'backports.zstd',
}
TOOLS = {
    '.NET SDK 10': 'Microsoft.DotNet.SDK.10',
    'LLVM clang (20+)': 'LLVM.LLVM', 'ld64.lld (LLVM Mach-O linker)': 'LLVM.LLVM',
    'spirv-cross': 'KhronosGroup.VulkanSDK', 'zstd': 'Meta.Zstandard',
}


def plan(rows, arm32=False):
    missing = {r['name'] for r in rows if not r['ok']}
    pip = [sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check']
    packages = [v for k, v in PACKAGES.items() if k in missing]
    if packages: yield pip + packages
    for name in dict.fromkeys(v for k, v in TOOLS.items() if k in missing):
        yield ['winget', 'install', '--id', name, '--exact', '--source', 'winget',
               '--silent', '--disable-interactivity', '--accept-source-agreements', '--accept-package-agreements']
    zig = WIN / 'build/tools/zig'
    if arm32 and not shutil.which('zig') and not (zig / 'ziglang/zig.exe').exists():
        yield pip + ['--target', str(zig), 'ziglang==0.15.2']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='install the listed dependencies, accepting WinGet package and source agreements')
    parser.add_argument('--arm32', action='store_true', help='also install the optional native C toolchain locally')
    args = parser.parse_args()
    if os.name != 'nt' or sys.version_info < (3, 12):
        parser.error('Use Windows with Python 3.12 or later.')
    rows = doctor.checks()
    commands = list(plan(rows, args.arm32))
    for cmd in commands:
        print(subprocess.list2cmdline(cmd), flush=True)
    for row in rows:
        if not row['ok'] and (row.get('manual') or row['name'].startswith(('Metal compiler', 'iPhoneOS SDK'))):
            print('Apple download required -', row['how'])
    if not args.apply:
        print('Preview only. Use --apply to install missing packages and build the native tools.')
        return 0
    failed = []
    for cmd in commands:
        try:
            if subprocess.run(cmd, cwd=ROOT).returncode: failed.append(cmd[-1] if cmd[0] != 'winget' else cmd[3])
        except OSError as exc:
            failed.append(str(exc))
    # Newly installed tools may not be on this process's inherited PATH yet.
    for env_var, rel in (('ProgramFiles', 'dotnet'), ('LOCALAPPDATA', 'Microsoft/WinGet/Links')):
        base = os.environ.get(env_var)
        if base:
            folder = Path(base) / rel
            if folder.is_dir(): os.environ['PATH'] = str(folder) + os.pathsep + os.environ['PATH']
    if shutil.which('dotnet'):
        if subprocess.run([sys.executable, WIN / 'build_ipa_windows.py', '--prepare-tools'], cwd=ROOT).returncode:
            failed.append('native .NET tools')
    try:
        result = subprocess.run([sys.executable, WIN / 'doctor.py', '--json'], cwd=ROOT, capture_output=True, text=True)
    except OSError as exc:
        print('Doctor check failed -', exc)
        if failed: print('Setup could not complete these steps -', ', '.join(failed))
        return 1
    try:
        post_rows = json.loads(result.stdout or '')
        if not isinstance(post_rows, list) or not all(isinstance(r, dict) for r in post_rows):
            raise ValueError('expected JSON list of check results')
    except ValueError:
        if result.stdout: print(result.stdout.rstrip())
        if result.stderr: print(result.stderr.rstrip())
        print('Doctor check returned invalid JSON.')
        if failed: print('Setup could not complete these steps -', ', '.join(failed))
        return 1
    auto_missing = [r for r in post_rows if r.get('required', True) and not r.get('manual', False) and not r.get('ok')]
    manual_missing = [r for r in post_rows if r.get('required', True) and r.get('manual', False) and not r.get('ok')]
    for row in auto_missing:
        print('Missing required tool -', row.get('name', ''), '-', row.get('how', ''))
    for row in manual_missing:
        print('Apple download required -', row.get('name', ''), '-', row.get('how', ''))
    if failed:
        print('Setup could not complete these steps -', ', '.join(failed))
        return 1
    if auto_missing:
        return 1
    if manual_missing:
        print('Automated Windows setup complete. Complete the manual Apple downloads above before building IPAs.')
        return 2
    return 1 if result.returncode else 0


if __name__ == '__main__':
    sys.exit(main())
