"""Regression tests for CRA CLI extraction path validation (dm/gfx/tools/cra.py)."""
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
import cra  # noqa: E402


def _adrp_add(at: int, reg: int, target: int) -> list[int]:
    d = ((target & ~0xfff) - (at & ~0xfff)) >> 12
    return [
        0x90000000 | (d & 3) << 29 | (d >> 2 & 0x7ffff) << 5 | reg,
        0x91000000 | (target & 0xfff) << 10 | reg << 5 | reg,
    ]


def _rev8(data: bytes) -> bytes:
    return bytes(int(f'{x:08b}'[::-1], 2) for x in data)


def _scramble_2021(path: str, plain: bytes) -> bytes:
    ks = (cra.keys_2021(path) * (len(plain) // 16 + 1))[:len(plain)]
    return bytes(a ^ b for a, b in zip(_rev8(plain), ks))


def _build_cra_2021_fixture(entries: list[tuple[str, bytes]]) -> tuple[bytes, bytes]:
    """Build a minimal synthetic (cra_bytes, nro_bytes) pair using the 2021 CRA layout."""
    table = 0x10000
    n = len(entries) + 1
    nro = bytearray(0x20000)
    nro[0x10:0x14] = b'NRO0'
    struct.pack_into('<I', nro, 0x24, 0x1000)
    at = 0x100
    words = _adrp_add(at, 10, table) + [
        0xb8a07800 | 9 << 16 | 10 << 5 | 8,
        0x52800000 | 0x2eca << 5 | 12,
        0x72a00000 | 0xce46 << 5 | 12,
    ]
    struct.pack_into(f'<{len(words)}I', nro, at, *words)

    o = table + 4 * n
    struct.pack_into('<i', nro, table, table - o)
    o += 0x12

    archive = bytearray(b'CRA.' + bytes(12))
    for i, (path, plain) in enumerate(entries, 1):
        off = len(archive)
        archive.extend(_scramble_2021(path, plain))
        want = zlib.crc32(plain) ^ cra.SUM_2021
        struct.pack_into('<i', nro, table + i * 4, table - o)
        rec = bytearray(0x11)
        struct.pack_into('<HB', rec, 0, 0, 0)
        struct.pack_into('<II', rec, 4, len(plain) ^ cra.SIZE_2021, want)
        rec[0xc:0x11] = (off ^ cra.OFF_2021).to_bytes(5, 'little')
        encoded_name = _rev8(bytes(c ^ ((i & 15) + 1) for c in path.encode('latin1'))) + b'\0'
        body = bytes(rec) + encoded_name
        nro[o:o + len(body)] = body
        o += len(body)

    return bytes(archive), bytes(nro)


class CraExtractSafety(unittest.TestCase):
    def run_cli(self, cra_path: Path, nro_path: Path, out_dir: Path | None = None) -> subprocess.CompletedProcess[str]:
        cmd = [sys.executable, str(REPO / 'dm/gfx/tools/cra.py'), str(cra_path), str(nro_path)]
        if out_dir is not None:
            cmd.append(str(out_dir))
        return subprocess.run(cmd, capture_output=True, text=True)

    def test_safe_extract_path_accepts_benign_relative_paths(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / 'out'
            self.assertEqual(cra.safe_extract_path(root, 'safe/ok.txt'), (root / 'safe/ok.txt').resolve())
            self.assertEqual(cra.safe_extract_path(root, 'nested/dir/file.bin'), (root / 'nested/dir/file.bin').resolve())
            self.assertEqual(cra.safe_extract_path(root, 'nested\\dir\\file.bin'), (root / 'nested/dir/file.bin').resolve())
            self.assertEqual(cra.safe_extract_path(root, 'top.bin'), (root / 'top.bin').resolve())

    def test_safe_extract_path_rejects_unsafe_entries(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / 'out'
            bad_entries = [
                '../cra_escape_probe.txt',
                'a/../../cra_escape_probe.txt',
                '..\\cra_escape_probe.txt',
                'a\\..\\..\\cra_escape_probe.txt',
                '/abs/path.txt',
                '\\abs\\path.txt',
                'C:\\Windows\\win.ini',
                'C:/Windows/win.ini',
                'C:relative.txt',
                '\\\\server\\share\\file.txt',
                'foo\0bar.txt',
                '',
                '.',
                './',
                './safe.txt',
                'a/./b.txt',
                'a//b.txt',
                'a/b/',
            ]
            for entry in bad_entries:
                with self.subTest(entry=entry):
                    with self.assertRaises(cra.Error) as cm:
                        cra.safe_extract_path(root, entry)
                    self.assertIsInstance(cm.exception, ValueError)
                    self.assertIn(repr(entry), str(cm.exception))

    def test_safe_extract_path_rejects_symlink_escapes_and_root_alias(self):
        with tempfile.TemporaryDirectory() as t:
            run_dir = Path(t)
            outside = run_dir / 'outside'
            outside.mkdir()
            out_dir = run_dir / 'out'
            out_dir.mkdir()
            try:
                os.symlink(outside, out_dir / 'escape_dir')
                os.symlink(outside / 'target.txt', out_dir / 'escape_file')
                os.symlink(out_dir, out_dir / 'self_dir')
            except OSError:
                self.skipTest('symlinks unavailable')
            for entry in ('escape_dir/cra_escape_probe.txt', 'escape_file', 'self_dir'):
                with self.subTest(entry=entry):
                    with self.assertRaises(cra.Error) as cm:
                        cra.safe_extract_path(out_dir, entry)
                    self.assertIn(repr(entry), str(cm.exception))

    def test_cli_extracts_benign_relative_path_and_lists_entries(self):
        with tempfile.TemporaryDirectory() as t:
            run_dir = Path(t)
            archive_bytes, nro_bytes = _build_cra_2021_fixture([('safe/ok.txt', b'hello cra')])
            cra_path = run_dir / 'ok.cra'
            nro_path = run_dir / 'ok.nro'
            out_dir = run_dir / 'out'
            cra_path.write_bytes(archive_bytes)
            nro_path.write_bytes(nro_bytes)

            list_res = self.run_cli(cra_path, nro_path)
            self.assertEqual(list_res.returncode, 0, list_res.stderr)
            self.assertIn('safe/ok.txt', list_res.stdout)
            self.assertFalse(out_dir.exists())

            ext_res = self.run_cli(cra_path, nro_path, out_dir)
            self.assertEqual(ext_res.returncode, 0, ext_res.stderr)
            self.assertEqual((out_dir / 'safe/ok.txt').read_bytes(), b'hello cra')

    def test_cli_rejects_traversal_absolute_backslash_and_drive_entries(self):
        cases = [
            ('parent_traversal', '../cra_escape_probe.txt'),
            ('nested_traversal', 'safe/../../cra_escape_probe.txt'),
            ('backslash_traversal', '..\\cra_escape_probe.txt'),
            ('absolute_path', '/abs/cra_escape_probe.txt'),
            ('windows_drive', 'C:\\cra_escape_probe.txt'),
        ]
        for label, entry_path in cases:
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory() as t:
                    trav_parent = Path(t)
                    trav_out = trav_parent / 'out'
                    trav_cra = trav_parent / 'trav.cra'
                    trav_nro = trav_parent / 'trav.nro'
                    archive_bytes, nro_bytes = _build_cra_2021_fixture([(entry_path, b'escaped')])
                    trav_cra.write_bytes(archive_bytes)
                    trav_nro.write_bytes(nro_bytes)

                    trav_res = self.run_cli(trav_cra, trav_nro, trav_out)
                    self.assertNotEqual(trav_res.returncode, 0)
                    self.assertIn(repr(entry_path), trav_res.stderr)
                    self.assertFalse((trav_parent / 'cra_escape_probe.txt').exists())
                    self.assertFalse(trav_out.exists())

    def test_cli_rejects_symlink_escape(self):
        with tempfile.TemporaryDirectory() as t:
            run_dir = Path(t)
            outside = run_dir / 'outside'
            outside.mkdir()
            out_dir = run_dir / 'out'
            out_dir.mkdir()
            try:
                os.symlink(outside, out_dir / 'escape')
            except OSError:
                self.skipTest('symlinks unavailable')

            archive_bytes, nro_bytes = _build_cra_2021_fixture([('escape/cra_escape_probe.txt', b'escaped')])
            cra_path = run_dir / 'symlink.cra'
            nro_path = run_dir / 'symlink.nro'
            cra_path.write_bytes(archive_bytes)
            nro_path.write_bytes(nro_bytes)

            res = self.run_cli(cra_path, nro_path, out_dir)
            self.assertNotEqual(res.returncode, 0)
            self.assertFalse((outside / 'cra_escape_probe.txt').exists())


if __name__ == '__main__':
    unittest.main()
