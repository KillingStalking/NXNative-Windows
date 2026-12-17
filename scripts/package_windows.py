"""Build a versioned Windows source distribution and SHA-256 checksum from the checkout."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from win import updates

EXCLUDE = ('dm/gfx/tests/', 'dm/tools/tests/', 'dm/host/tests/', 'dm/ios/tests/',
           'dm/tools/fuzz/', 'dm/tools/ghidra/', 'dm/third_party/flip/',
           'dm/tools/nx_extract_bin/', 'dm/gfx/tools/spirv_cross_bin/', 'dm/gfx/tools/dmsh_xlate_bin/',
           'win/build/', 'win/sdk/out/', 'win/toolchain.json', 'win/gui_settings.json', 'win/VERSION')
ENTRY_POINTS = ('Setup-Windows.bat', 'Build-IPA-GUI.bat', 'scripts/setup_windows.py', 'scripts/package_windows.py',
                'scripts/benchmark_windows.py', 'win/updates.py', 'win/library.py', 'win/freshness.py', 'win/tests/test_builder.py')


def files():
    tracked = subprocess.check_output(['git', 'ls-files', '-z', '--', 'dm', 'scripts', 'win',
                                       'LICENSE', 'README.md', '*.bat'], cwd=ROOT).decode().split('\0')
    for name in sorted(set(tracked).union(ENTRY_POINTS)):
        if not name or name.startswith(EXCLUDE): continue
        path = ROOT / name
        if path.is_symlink() or not path.is_file():
            raise SystemExit(f'Missing release input {name}. Check the sparse checkout.')
        if path.suffix.lower() in ('.keys', '.ipa', '.xip', '.nsp', '.xci', '.nup', '.nsz', '.xcz', '.pfx', '.pem'):
            raise SystemExit(f'Unexpected private file type in release inputs at {name}')
        yield name


def package(tag, destination):
    if not updates.version(tag): raise ValueError('Use a Windows tag such as win-v2.0.0')
    destination.mkdir(parents=True, exist_ok=True)
    stem = 'NXNative-' + tag
    archive = destination / (stem + '.zip')
    tmp = archive.with_suffix('.partial')
    try:
        with zipfile.ZipFile(tmp, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=5) as z:
            for name in files(): z.write(ROOT / name, stem + '/' + name)
            z.writestr(stem + '/win/VERSION', tag + '\n')
        with zipfile.ZipFile(tmp) as z:
            if bad := z.testzip(): raise ValueError(f'Corrupt archive member {bad}')
        tmp.replace(archive)
    finally:
        tmp.unlink(missing_ok=True)
    with archive.open('rb') as f: digest = hashlib.file_digest(f, 'sha256').hexdigest()
    # Some sha256sum builds interpret the CR in Windows line endings as part of the filename.
    archive.with_suffix('.zip.sha256').write_text(f'{digest}  {archive.name}\n', encoding='ascii', newline='\n')
    print(f'{archive} ({archive.stat().st_size / 2**20:.1f} MB)\nSHA-256 {digest}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tag')
    parser.add_argument('--out', type=Path, default=ROOT / 'win/build/releases')
    args = parser.parse_args()
    package(args.tag, args.out)
