"""Install missing Windows builder dependencies and verify the resulting toolchain."""
import argparse
import glob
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


def _refresh_path(vulkan_glob=r'C:\VulkanSDK\*\Bin'):
    folders = []
    pf = os.environ.get('ProgramFiles')
    if pf:
        folders.extend((Path(pf) / 'dotnet', Path(pf) / 'LLVM/bin'))
    la = os.environ.get('LOCALAPPDATA')
    if la:
        folders.append(Path(la) / 'Microsoft/WinGet/Links')
    vk = os.environ.get('VULKAN_SDK')
    if vk:
        folders.append(Path(vk) / 'Bin')
    folders.extend(Path(p) for p in sorted(glob.glob(vulkan_glob), reverse=True))
    path = os.environ.get('PATH', '')
    existing = {os.path.normcase(p) for p in path.split(os.pathsep) if p}
    add = []
    for folder in folders:
        s = str(folder)
        key = os.path.normcase(s)
        if folder.is_dir() and key not in existing:
            add.append(s)
            existing.add(key)
    if add:
        os.environ['PATH'] = os.pathsep.join(add) + (os.pathsep + path if path else '')


def classify_exit(rows, failed):
    if failed:
        return 1
    missing_required = [r for r in rows if r.get('required', True) and not r.get('ok')]
    if not missing_required:
        return 0
    if all(r.get('manual', False) for r in missing_required):
        return 2
    return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='install the listed dependencies, accepting WinGet package and source agreements')
    parser.add_argument('--arm32', action='store_true', help='also install the optional native C toolchain locally')
    args = parser.parse_args()
    if os.name != 'nt' or sys.version_info < (3, 12):
        parser.error('Use Windows with Python 3.12 or later.')
    try:
        rows = doctor.checks()
    except doctor.tc.ToolchainConfigError as exc:
        print(f'[RED] {exc}', file=sys.stderr)
        return 1
    commands = list(plan(rows, args.arm32))
    for cmd in commands:
        print(subprocess.list2cmdline(cmd), flush=True)
    for row in rows:
        if not row['ok'] and row.get('manual'):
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
    _refresh_path()
    if shutil.which('dotnet'):
        if subprocess.run([sys.executable, WIN / 'build_ipa_windows.py', '--prepare-tools'], cwd=ROOT).returncode:
            failed.append('native .NET tools')
    doctor.clear_caches()
    rows = doctor.checks()
    doctor.print_report(rows)
    if failed:
        print('Setup could not complete these steps -', ', '.join(failed))
    rc = classify_exit(rows, failed)
    if rc == 2:
        print('Automated setup complete. Manual Apple downloads are still required.')
    elif rc == 1 and not failed:
        missing_auto = [r['name'] for r in rows if r.get('required', True) and not r.get('ok') and not r.get('manual', False)]
        if missing_auto:
            print('Required automated tools still missing -', ', '.join(missing_auto))
    return rc


if __name__ == '__main__':
    sys.exit(main())
