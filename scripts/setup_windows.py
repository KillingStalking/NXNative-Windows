"""Install missing Windows builder dependencies and verify the resulting toolchain."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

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


def _step_label(cmd):
    if cmd and cmd[0] == 'winget' and len(cmd) > 3:
        return f'Installing {cmd[3]}'
    if cmd and any('ziglang' in str(part) for part in cmd):
        return 'Installing ARM32 Zig toolchain'
    return 'Installing Python packages'


def _emit(ev):
    print(json.dumps(ev), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='install the listed dependencies, accepting WinGet package and source agreements')
    parser.add_argument('--arm32', action='store_true', help='also install the optional native C toolchain locally')
    parser.add_argument('--progress', choices=('plain', 'json'), default='plain', help='progress output format')
    args = parser.parse_args()
    if os.name != 'nt' or sys.version_info < (3, 12):
        parser.error('Use Windows with Python 3.12 or later.')
    json_mode = args.progress == 'json'
    rows = doctor.checks()
    commands = list(plan(rows, args.arm32))
    for cmd in commands:
        print(subprocess.list2cmdline(cmd), flush=True)
    for row in rows:
        if not row['ok'] and row['name'].startswith(('Metal compiler', 'iPhoneOS SDK')):
            print('Apple download required -', row['how'], flush=True)
    if not args.apply:
        print('Preview only. Use --apply to install missing packages and build the native tools.')
        return 0
    total_steps = len(commands) + 2
    step = 0
    failed = []
    for cmd in commands:
        step += 1
        label = _step_label(cmd)
        t0 = time.monotonic()
        if json_mode:
            _emit({'ev': 'stage', 'k': step, 'n': total_steps, 'name': label, 'indeterminate': True})
        ok = True
        try:
            if subprocess.run(cmd, cwd=ROOT).returncode:
                ok = False
                failed.append(cmd[-1] if cmd[0] != 'winget' else cmd[3])
        except OSError as exc:
            ok = False
            failed.append(str(exc))
        if json_mode:
            _emit({'ev': 'stage_end', 'k': step, 'n': total_steps, 'name': label, 'elapsed': round(time.monotonic() - t0, 2), 'ok': ok})
    # Newly installed tools may not be on this process's inherited PATH yet.
    for folder in (Path(os.environ.get('ProgramFiles', '')) / 'dotnet', Path(os.environ.get('LOCALAPPDATA', '')) / 'Microsoft/WinGet/Links'):
        if folder.is_dir(): os.environ['PATH'] = str(folder) + os.pathsep + os.environ['PATH']
    step += 1
    t0 = time.monotonic()
    if json_mode:
        _emit({'ev': 'stage', 'k': step, 'n': total_steps, 'name': 'Building native .NET tools', 'indeterminate': True})
    tools_ok = True
    if shutil.which('dotnet'):
        if subprocess.run([sys.executable, WIN / 'build_ipa_windows.py', '--prepare-tools'], cwd=ROOT).returncode:
            tools_ok = False
            failed.append('native .NET tools')
    if json_mode:
        _emit({'ev': 'stage_end', 'k': step, 'n': total_steps, 'name': 'Building native .NET tools', 'elapsed': round(time.monotonic() - t0, 2), 'ok': tools_ok})
    step += 1
    t0 = time.monotonic()
    if json_mode:
        _emit({'ev': 'stage', 'k': step, 'n': total_steps, 'name': 'Verifying toolchain', 'indeterminate': True})
    result = subprocess.run([sys.executable, WIN / 'doctor.py'], cwd=ROOT)
    if json_mode:
        _emit({'ev': 'stage_end', 'k': step, 'n': total_steps, 'name': 'Verifying toolchain', 'elapsed': round(time.monotonic() - t0, 2), 'ok': result.returncode == 0})
    if failed: print('Setup could not complete these steps -', ', '.join(failed), flush=True)
    return 1 if failed or result.returncode else 0


if __name__ == '__main__':
    sys.exit(main())
