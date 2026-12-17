"""Tests for dm/tools/extract_paths.py."""
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools'))
import extract_paths
import tool_inputs


class SafeExtractPathTests(unittest.TestCase):
    def test_valid_relative_paths_with_path_and_str_root(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / 'out'
            root.mkdir()
            expected = (root / 'nested/dir/file.bin').resolve()
            self.assertEqual(extract_paths.safe_extract_path(root, 'nested/dir/file.bin'), expected)
            self.assertEqual(extract_paths.safe_extract_path(str(root), 'nested/dir/file.bin'), expected)
            self.assertEqual(extract_paths.safe_extract_path(root, 'top.txt'), (root / 'top.txt').resolve())

    def test_backslash_flag(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / 'out'
            root.mkdir()
            with self.assertRaises(ValueError) as cm:
                extract_paths.safe_extract_path(root, 'nested\\dir\\file.bin')
            self.assertIn(repr('nested\\dir\\file.bin'), str(cm.exception))

            self.assertEqual(
                extract_paths.safe_extract_path(root, 'nested\\dir\\file.bin', allow_backslash=True),
                (root / 'nested/dir/file.bin').resolve(),
            )
            for bad in ('..\\escape.txt', 'a\\..\\..\\escape.txt', '\\abs\\path', '\\\\server\\share\\file', 'C:\\win.ini'):
                with self.subTest(bad=bad):
                    with self.assertRaises(ValueError) as cm:
                        extract_paths.safe_extract_path(root, bad, allow_backslash=True)
                    self.assertIn(repr(bad), str(cm.exception))

    def test_reject_empty_or_dot_segments_flag(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / 'out'
            root.mkdir()
            expected = (root / 'dir/b.bin').resolve()
            self.assertEqual(extract_paths.safe_extract_path(root, 'dir/./b.bin'), expected)
            self.assertEqual(extract_paths.safe_extract_path(root, 'dir//b.bin'), expected)
            self.assertEqual(extract_paths.safe_extract_path(root, './dir/b.bin'), expected)

            for bad in ('dir/./b.bin', 'dir//b.bin', './dir/b.bin', 'dir/', '.', './', '..'):
                with self.subTest(bad=bad):
                    with self.assertRaises(ValueError) as cm:
                        extract_paths.safe_extract_path(root, bad, reject_empty_or_dot_segments=True)
                    self.assertIn(repr(bad), str(cm.exception))

    def test_rejects_nul_drives_unc_traversal_and_empty(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / 'out'
            root.mkdir()
            bad_cases = (
                '',
                '.',
                './',
                '/',
                '/etc/passwd',
                '//server/share/file',
                '\\abs\\path',
                '\\\\server\\share\\file',
                'C:relative.txt',
                'C:/Windows/win.ini',
                'C:\\Windows\\win.ini',
                '../escape.txt',
                'a/../../escape.txt',
                'foo\0bar.txt',
                '\0',
                None,
                123,
            )
            for allow_backslash in (False, True):
                for reject_dots in (False, True):
                    for bad in bad_cases:
                        with self.subTest(allow_backslash=allow_backslash, reject_dots=reject_dots, bad=bad):
                            with self.assertRaises(ValueError) as cm:
                                extract_paths.safe_extract_path(
                                    root,
                                    bad,  # type: ignore[arg-type]
                                    allow_backslash=allow_backslash,
                                    reject_empty_or_dot_segments=reject_dots,
                                )
                            self.assertIn(repr(bad), str(cm.exception))

    def test_symlink_confinement(self):
        with tempfile.TemporaryDirectory() as t:
            base = Path(t)
            outside = base / 'outside'
            outside.mkdir()
            root = base / 'out'
            (root / 'inside').mkdir(parents=True)
            try:
                (root / 'escape').symlink_to(outside)
                (root / 'alias').symlink_to(root / 'inside')
            except OSError:
                self.skipTest('symlinks unavailable')

            with self.assertRaises(ValueError):
                extract_paths.safe_extract_path(root, 'escape/canary.txt')
            self.assertEqual(
                extract_paths.safe_extract_path(root, 'alias/ok.txt'),
                (root / 'inside/ok.txt').resolve(),
            )


class SafeSymlinkTargetTests(unittest.TestCase):
    def test_valid_in_root_relative_targets(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / 'out'
            dst = root / 'iPhoneOS.sdk/F.framework/Versions/A/Headers/up.h'
            expected = (root / 'iPhoneOS.sdk/F.framework/Other/up.h').resolve()
            self.assertEqual(extract_paths.safe_symlink_target(root, dst, '../../../Other/up.h'), expected)
            self.assertEqual(extract_paths.safe_symlink_target(str(root), str(dst), 'sibling.h'), (dst.parent / 'sibling.h').resolve())

    def test_rejects_root_escape_anchored_drive_backslash_and_nul(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / 'out'
            (root / 'sdk').mkdir(parents=True)
            dst = root / 'sdk/link'
            bad_targets = (
                '',
                '..',
                '../../secret.txt',
                '/etc/passwd',
                '//server/share/file',
                '\\abs\\file',
                '\\\\server\\share\\file',
                'a\\b',
                'C:secret.txt',
                'C:/secret.txt',
                'C:\\secret.txt',
                'ok\0bad',
                None,
            )
            for target in bad_targets:
                with self.subTest(target=target):
                    with self.assertRaises(ValueError) as cm:
                        extract_paths.safe_symlink_target(root, dst, target)  # type: ignore[arg-type]
                    self.assertIn(repr(target), str(cm.exception))

            # '.' from a direct child of root resolves to root itself and must be rejected.
            with self.assertRaises(ValueError):
                extract_paths.safe_symlink_target(root, root / 'top_link', '.')

    def test_rejects_preexisting_symlink_escape(self):
        with tempfile.TemporaryDirectory() as t:
            base = Path(t)
            secret = base / 'secret.txt'
            secret.write_bytes(b'secret')
            root = base / 'out'
            (root / 'sdk').mkdir(parents=True)
            try:
                (root / 'sdk/escape').symlink_to(secret)
            except OSError:
                self.skipTest('symlinks unavailable')

            with self.assertRaises(ValueError):
                extract_paths.safe_symlink_target(root, root / 'sdk/link', 'escape')


class ToolInputsDiscoveryTests(unittest.TestCase):
    def test_shader_split_files_includes_extract_paths(self):
        files = tool_inputs.shader_split_files(REPO)
        self.assertIn(REPO / 'dm/tools/extract_paths.py', files)


if __name__ == '__main__':
    unittest.main()
