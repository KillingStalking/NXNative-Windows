"""Time cold, unchanged and single-edit host Metal builds without touching game files."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory(prefix='nxw-benchmark-') as tmp:
        folder = Path(tmp)
        sources = []
        for src in sorted((ROOT / 'dm/gfx/msl').glob('*.metal')):
            sources.append(Path(shutil.copy2(src, folder)))
        header = folder / 'host_msl_gen.h'
        env = dict(os.environ, PYTHONPATH=str(ROOT / 'win/pyshim'), PYTHONUTF8='1',
                   NXW_HOST_MSL_CACHE=str(folder / 'cache'))
        cmd = [sys.executable, ROOT / 'dm/gfx/tools/host_msl.py', '--sdk', 'iphoneos',
               '--min', '26.0', header, *sources]
        for label in ('Cold', 'Unchanged', 'One edit', 'Clean reference'):
            if label == 'One edit':
                with sources[0].open('ab') as f:
                    f.write(b'\n// Benchmark input change\n')
            if label == 'Clean reference':
                expected = header.read_bytes()
                header.unlink()
                env['NXW_HOST_MSL_CACHE'] = str(folder / 'clean')
            start = time.perf_counter()
            subprocess.run(cmd, check=True, env=env)
            print(f'{label:<16} {time.perf_counter() - start:.3f} s', flush=True)
            data = header.read_bytes()
            if b'#define HOST_MSL_COMPILER "none"' in data:
                raise SystemExit('Metal compiler unavailable')
            if label == 'Clean reference' and data != expected:
                raise SystemExit('Cached and clean headers differ')
        print(f'{len(sources)} shaders, cached and clean headers match')


if __name__ == '__main__':
    main()
