"""Unit tests for the shared dm/gfx/tools/metallib_build.py Metal compilation and linking helper."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
TOOLS = REPO / 'dm/gfx/tools'
sys.path.insert(0, str(TOOLS))

import dmsh_pch  # noqa: E402
import gl_shaders  # noqa: E402
import metallib_build  # noqa: E402
import vk_shaders  # noqa: E402


class LinkMetallibTests(unittest.TestCase):
    def test_direct_link_uses_relative_paths_with_cwd(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            airs = [str(root / 'sub' / 'a.macosx.air'), str(root / 'sub' / 'b.macosx.air')]
            lib = str(root / 'out' / 'shaders.metallib')
            calls = []

            def fake_run(cmd, **kw):
                calls.append((cmd, kw))
                return subprocess.CompletedProcess(cmd, 0, '', '')

            metallib_build.link_metallib('macosx', airs, lib, cwd=str(root / 'sub'), run=fake_run)

            self.assertEqual(len(calls), 1)
            cmd, kw = calls[0]
            self.assertEqual(cmd, ['xcrun', '-sdk', 'macosx', 'metallib', 'a.macosx.air', 'b.macosx.air', '-o', os.path.abspath(lib)])
            self.assertEqual(kw, {'check': True, 'cwd': str(root / 'sub')})

    def test_windows_chunking_batches_recursively_and_cleans_up_parts(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            air_dir = root / 'airs'
            air_dir.mkdir()
            # 350 files with ~90-char relative names -> ~31,850 bytes (> 26,000 threshold, splits into 2 batches <= 24,000)
            airs = [str(air_dir / (f'shader_{i:04d}_' + 'x' * 72 + '.iphoneos.air')) for i in range(350)]
            lib = str(root / 'vk_shaders.metallib')
            calls = []
            created_parts = []

            def fake_run(cmd, **kw):
                calls.append((cmd, kw))
                out_path = cmd[cmd.index('-o') + 1]
                with open(out_path, 'wb') as f:
                    f.write(b'MTLB')
                if '.part' in os.path.basename(out_path):
                    created_parts.append(out_path)
                return subprocess.CompletedProcess(cmd, 0, '', '')

            with mock.patch.object(metallib_build.os, 'name', 'nt'):
                metallib_build.link_metallib('iphoneos', airs, lib, cwd=str(air_dir), run=fake_run)

            # Expect at least 2 part links + 1 final recursive link
            self.assertGreaterEqual(len(created_parts), 2)
            self.assertEqual(len(calls), len(created_parts) + 1)

            # Each intermediate batch must respect the 24 KB limit and use cwd
            for idx, (cmd, kw) in enumerate(calls[:-1]):
                self.assertEqual(cmd[:4], ['xcrun', '-sdk', 'iphoneos', 'metallib'])
                o_idx = cmd.index('-o')
                batch_inputs = cmd[4:o_idx]
                self.assertLessEqual(sum(len(x) + 1 for x in batch_inputs), 24000)
                self.assertEqual(cmd[o_idx + 1], os.path.abspath(f'{lib}.part{idx}.metallib'))
                self.assertEqual(kw, {'check': True, 'cwd': str(air_dir)})

            # Final recursive link combines all parts with cwd=None
            final_cmd, final_kw = calls[-1]
            self.assertEqual(final_cmd, ['xcrun', '-sdk', 'iphoneos', 'metallib', *created_parts, '-o', os.path.abspath(lib)])
            self.assertEqual(final_kw, {'check': True, 'cwd': None})

            # All intermediate .partN.metallib files must be removed, final lib remains
            for p in created_parts:
                self.assertFalse(os.path.exists(p), f'intermediate part was not cleaned up: {p}')
            self.assertTrue(os.path.isfile(lib))

    def test_windows_chunking_cleans_up_parts_on_final_link_error(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            air_dir = root / 'airs'
            air_dir.mkdir()
            airs = [str(air_dir / (f'shader_{i:04d}_' + 'y' * 72 + '.macosx.air')) for i in range(350)]
            lib = str(root / 'gl_shaders.metallib')
            created_parts = []

            def fake_run(cmd, **kw):
                out_path = cmd[cmd.index('-o') + 1]
                if '.part' in os.path.basename(out_path):
                    with open(out_path, 'wb') as f:
                        f.write(b'PART')
                    created_parts.append(out_path)
                    return subprocess.CompletedProcess(cmd, 0, '', '')
                raise subprocess.CalledProcessError(1, cmd, stderr='link failed')

            with mock.patch.object(metallib_build.os, 'name', 'nt'), self.assertRaises(subprocess.CalledProcessError):
                metallib_build.link_metallib('macosx', airs, lib, cwd=str(air_dir), run=fake_run)

            self.assertGreaterEqual(len(created_parts), 2)
            for p in created_parts:
                self.assertFalse(os.path.exists(p), f'intermediate part leaked on final link error: {p}')

    def test_windows_chunking_cleans_up_parts_on_mid_batch_error(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            air_dir = root / 'airs'
            air_dir.mkdir()
            airs = [str(air_dir / (f'shader_{i:04d}_' + 'z' * 72 + '.macosx.air')) for i in range(350)]
            lib = str(root / 'gl_shaders.metallib')
            created_parts = []

            def fake_run(cmd, **kw):
                out_path = cmd[cmd.index('-o') + 1]
                if out_path.endswith('.part0.metallib'):
                    with open(out_path, 'wb') as f:
                        f.write(b'PART0')
                    created_parts.append(out_path)
                    return subprocess.CompletedProcess(cmd, 0, '', '')
                raise subprocess.CalledProcessError(2, cmd, stderr='part1 failed')

            with mock.patch.object(metallib_build.os, 'name', 'nt'), self.assertRaises(subprocess.CalledProcessError):
                metallib_build.link_metallib('macosx', airs, lib, cwd=str(air_dir), run=fake_run)

            self.assertEqual(len(created_parts), 1)
            self.assertFalse(os.path.exists(created_parts[0]), 'part0 leaked when part1 failed')


class BuildMetallibTests(unittest.TestCase):
    def test_build_metallib_non_pch_compiles_and_links(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            msl = str(root / 'src' / 'a.metal')
            Path(msl).parent.mkdir()
            Path(msl).write_text('#include <metal_stdlib>\n')
            out = str(root / 'out')
            calls = []

            def fake_run(cmd, **kw):
                calls.append((cmd, kw))
                return subprocess.CompletedProcess(cmd, 0, '', '')

            lib = metallib_build.build_metallib(
                [msl], out, 'macosx', ['-mmacosx-version-min=15.0'],
                lib_name='custom.metallib', run=fake_run, use_pch=False,
            )

            self.assertEqual(lib, os.path.join(out, 'custom.metallib'))
            self.assertTrue(Path(out).is_dir())
            self.assertEqual(len(calls), 2)
            comp_cmd, comp_kw = calls[0]
            self.assertEqual(
                comp_cmd,
                ['xcrun', '-sdk', 'macosx', 'metal', '-c', '-fpreserve-invariance', '-fwrapv', '-mmacosx-version-min=15.0', msl, '-o', str(root / 'src' / 'a.macosx.air')],
            )
            self.assertEqual(comp_kw, {'capture_output': True, 'text': True})
            link_cmd, link_kw = calls[1]
            self.assertEqual(link_cmd, ['xcrun', '-sdk', 'macosx', 'metallib', 'a.macosx.air', '-o', os.path.abspath(lib)])
            self.assertEqual(link_kw, {'check': True, 'cwd': str(root / 'src')})

    def test_build_metallib_pch_path_and_error_propagation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            msl = str(root / 's.metal')
            Path(msl).write_text('#include <metal_stdlib>\n')
            out = str(root / 'out')
            pch_calls = []
            link_calls = []

            def fake_pch(metal_cmd, src, air):
                pch_calls.append((metal_cmd, src, air))

            def fake_run(cmd, **kw):
                link_calls.append((cmd, kw))
                return subprocess.CompletedProcess(cmd, 0, '', '')

            with mock.patch.object(dmsh_pch, 'compile', side_effect=fake_pch):
                lib = metallib_build.build_metallib([msl], out, 'iphoneos', ['-mios-version-min=18.0'], lib_name='test.metallib', run=fake_run, use_pch=True)

            self.assertEqual(lib, os.path.join(out, 'test.metallib'))
            self.assertEqual(len(pch_calls), 1)
            self.assertEqual(pch_calls[0][0], ['xcrun', '-sdk', 'iphoneos', 'metal', '-c', '-fpreserve-invariance', '-fwrapv', '-mios-version-min=18.0'])
            self.assertEqual(pch_calls[0][1:], (msl, str(root / 's.iphoneos.air')))
            self.assertEqual(len(link_calls), 1)

            # Error propagation on PCH CalledProcessError
            errors = []
            def fail_pch(metal_cmd, src, air):
                raise subprocess.CalledProcessError(1, metal_cmd, stderr=b'syntax error in shader\n')

            def stop(msg):
                errors.append(msg)
                raise RuntimeError(msg)

            with mock.patch.object(dmsh_pch, 'compile', side_effect=fail_pch), self.assertRaises(RuntimeError):
                metallib_build.build_metallib([msl], out, 'iphoneos', [], lib_name='test.metallib', run=fake_run, use_pch=True, on_error=stop)
            self.assertEqual(errors, [f'{msl}: metal compile failed: syntax error in shader'])

            # Error propagation on non-PCH non-zero returncode
            errors.clear()
            def fail_run(cmd, **kw):
                return subprocess.CompletedProcess(cmd, 1, '', 'bad flag error\n')

            with self.assertRaises(RuntimeError):
                metallib_build.build_metallib([msl], out, 'macosx', [], lib_name='test.metallib', run=fail_run, use_pch=False, on_error=stop)
            self.assertEqual(errors, [f'{msl}: metal compile failed: bad flag error'])

    def test_gl_and_vk_shaders_delegate_without_local_link_helper(self):
        self.assertFalse(hasattr(gl_shaders, '_link_metallib'))
        self.assertFalse(hasattr(vk_shaders, '_link_metallib'))
        with tempfile.TemporaryDirectory() as td:
            msl = str(Path(td) / 's.metal')
            Path(msl).write_text('#include <metal_stdlib>\n')
            for mod, expected_name in ((gl_shaders, 'gl_shaders.metallib'), (vk_shaders, 'vk_shaders.metallib')):
                calls = []
                def fake_run(cmd, calls=calls, **kw):
                    calls.append(cmd)
                    return subprocess.CompletedProcess(cmd, 0, '', '')
                out_dir = str(Path(td) / mod.__name__)
                with self.subTest(mod=mod.__name__), mock.patch.object(mod.subprocess, 'run', side_effect=fake_run):
                    lib = mod.metallib([msl], out_dir, 'macosx', ['-mmacosx-version-min=15.0'])
                self.assertEqual(lib, os.path.join(out_dir, expected_name))
                self.assertEqual(len(calls), 2)


if __name__ == '__main__':
    unittest.main()
