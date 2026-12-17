#!/usr/bin/env python3
"""Unit tests for win/dotnet_tools.py and its integration with build_ipa_windows.py and sync_helper.py."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

WIN = Path(__file__).resolve().parents[1]
if str(WIN) not in sys.path:
    sys.path.insert(0, str(WIN))

import build_ipa_windows
import dotnet_tools
import sync_helper


def _write_fake_tool(exe: Path, content: bytes = b'exe', dll_content: bytes = b'dll') -> None:
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(content)
    exe.with_suffix('.dll').write_bytes(dll_content)


class DotnetToolsTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.repo = Path(td.name).resolve()

    def test_canonical_specs_and_no_duplication_in_callers(self):
        self.assertEqual(set(dotnet_tools.TOOL_SPECS), {'dmsh_xlate', 'nx_extract'})
        xl = dotnet_tools.TOOL_SPECS['dmsh_xlate']
        nx = dotnet_tools.TOOL_SPECS['nx_extract']
        self.assertEqual(xl.proj_rel, 'dm/gfx/tools/dmsh_xlate/dmsh_xlate.csproj')
        self.assertEqual(xl.out_rel, 'win/build/tools/dmsh_xlate')
        self.assertEqual(xl.extra_build_args('abc123'), ('-p:XlateSourceSha=abc123',))
        self.assertEqual(nx.proj_rel, 'dm/tools/nx_extract/nx_extract.csproj')
        self.assertEqual(nx.out_rel, 'win/build/tools/nx_extract')
        self.assertEqual(nx.extra_build_args('def456'), ())

        for rel in ('build_ipa_windows.py', 'sync_helper.py'):
            src = (WIN / rel).read_text(encoding='utf-8')
            self.assertNotIn('.csproj', src, rel)
            self.assertNotIn('build/tools/dmsh_xlate', src, rel)
            self.assertNotIn('build/tools/nx_extract', src, rel)
            self.assertIsNone(re.search(r"""['"]dotnet['"]\s*,\s*['"](?:publish|build)['"]""", src), rel)

    def test_cached_tool_sha_hit_miss_and_dll_invalidation(self):
        exe = dotnet_tools.TOOL_SPECS['dmsh_xlate'].exe_path(self.repo)
        self.assertIsNone(dotnet_tools.cached_tool_sha(exe))

        _write_fake_tool(exe, b'apphost-v1', b'managed-v1')
        sha_calls = []

        def fake_run(cmd, **kwargs):
            sha_calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout='sha-v1\n', stderr='')

        with mock.patch.object(dotnet_tools.subprocess, 'run', side_effect=fake_run):
            self.assertEqual(dotnet_tools.cached_tool_sha(exe), 'sha-v1')
            self.assertEqual(len(sha_calls), 1)
            # Second call hits .sha_cache without spawning subprocess.
            self.assertEqual(dotnet_tools.cached_tool_sha(exe), 'sha-v1')
            self.assertEqual(len(sha_calls), 1)

        # Updating only the managed DLL invalidates the cache even with an identical apphost.
        exe.with_suffix('.dll').write_bytes(b'managed-v2-longer')
        with mock.patch.object(
            dotnet_tools.subprocess,
            'run',
            return_value=subprocess.CompletedProcess([], 0, stdout='sha-v2\n', stderr=''),
        ) as run_mock:
            self.assertEqual(dotnet_tools.cached_tool_sha(exe), 'sha-v2')
            run_mock.assert_called_once()

        # Non-zero exit from --source-sha returns None.
        exe.with_suffix('.sha_cache').unlink()
        with mock.patch.object(
            dotnet_tools.subprocess,
            'run',
            return_value=subprocess.CompletedProcess([], 1, stdout='', stderr='boom'),
        ):
            self.assertIsNone(dotnet_tools.cached_tool_sha(exe))

    def test_ensure_tool_skips_when_r2r_and_cached_sha_match(self):
        spec = dotnet_tools.TOOL_SPECS['dmsh_xlate']
        exe = spec.exe_path(self.repo)
        _write_fake_tool(exe)
        (spec.out_dir(self.repo) / '.r2r').write_text('1\n', encoding='utf-8')
        st = exe.stat()
        dll = exe.with_suffix('.dll').stat()
        exe.with_suffix('.sha_cache').write_text(
            f'{st.st_size}:{st.st_mtime_ns}:{dll.st_size}:{dll.st_mtime_ns}\nsha-ok\n',
            encoding='utf-8',
        )

        with mock.patch.object(dotnet_tools.subprocess, 'run') as run_mock:
            res = dotnet_tools.ensure_tool(self.repo, 'dmsh_xlate', 'sha-ok')

        run_mock.assert_not_called()
        self.assertEqual(
            res,
            {
                'exe': str(exe),
                'want_sha': 'sha-ok',
                'before_sha': 'sha-ok',
                'after_sha': 'sha-ok',
                'rebuilt': False,
                'match': True,
                'error': '',
            },
        )

    def test_ensure_tool_r2r_fallback_marker_and_sha_cache_invalidation(self):
        spec = dotnet_tools.TOOL_SPECS['dmsh_xlate']
        exe = spec.exe_path(self.repo)
        _write_fake_tool(exe, b'exe-old', b'dll-old')
        # Plant a stale .sha_cache matching current file stats, with no .r2r marker.
        st = exe.stat()
        dll = exe.with_suffix('.dll').stat()
        cache = exe.with_suffix('.sha_cache')
        cache.write_text(
            f'{st.st_size}:{st.st_mtime_ns}:{dll.st_size}:{dll.st_mtime_ns}\nsha-stale\n',
            encoding='utf-8',
        )

        cmds = []

        def fake_run(cmd, **kwargs):
            cmds.append(cmd)
            if cmd[:2] == ['dotnet', 'publish']:
                return subprocess.CompletedProcess(cmd, 1, stdout='', stderr='r2r unsupported')
            if cmd[:2] == ['dotnet', 'build']:
                # Keep same size/mtime on exe/dll to prove stale .sha_cache was unlinked.
                return subprocess.CompletedProcess(cmd, 0, stdout='', stderr='')
            if cmd[1:] == ['--source-sha']:
                return subprocess.CompletedProcess(cmd, 0, stdout='sha-new\n', stderr='')
            raise AssertionError(f'unexpected command: {cmd}')

        with mock.patch.object(dotnet_tools.subprocess, 'run', side_effect=fake_run):
            res = dotnet_tools.ensure_tool(self.repo, 'dmsh_xlate', 'sha-new')

        self.assertEqual([c[:2] for c in cmds], [['dotnet', 'publish'], ['dotnet', 'build'], [str(exe), '--source-sha']])
        self.assertIn('-p:PublishReadyToRun=true', cmds[0])
        self.assertIn('-p:XlateSourceSha=sha-new', cmds[0])
        self.assertIn('-p:XlateSourceSha=sha-new', cmds[1])
        self.assertTrue((spec.out_dir(self.repo) / '.r2r').is_file())
        self.assertTrue(cache.is_file())
        self.assertEqual(cache.read_text(encoding='utf-8').splitlines()[1], 'sha-new')
        self.assertTrue(res['rebuilt'])
        self.assertTrue(res['match'])
        self.assertEqual(res['before_sha'], 'sha-stale')
        self.assertEqual(res['after_sha'], 'sha-new')
        self.assertEqual(res['error'], '')

    def test_ensure_tool_force_rebuild_even_when_up_to_date(self):
        spec = dotnet_tools.TOOL_SPECS['nx_extract']
        exe = spec.exe_path(self.repo)
        _write_fake_tool(exe)
        (spec.out_dir(self.repo) / '.r2r').write_text('1\n', encoding='utf-8')
        st = exe.stat()
        dll = exe.with_suffix('.dll').stat()
        exe.with_suffix('.sha_cache').write_text(
            f'{st.st_size}:{st.st_mtime_ns}:{dll.st_size}:{dll.st_mtime_ns}\nnx-sha\n',
            encoding='utf-8',
        )

        cmds = []

        def fake_run(cmd, **kwargs):
            cmds.append(cmd)
            if cmd[:2] == ['dotnet', 'publish']:
                return subprocess.CompletedProcess(cmd, 0, stdout='', stderr='')
            if cmd[1:] == ['--source-sha']:
                return subprocess.CompletedProcess(cmd, 0, stdout='nx-sha\n', stderr='')
            raise AssertionError(f'unexpected command: {cmd}')

        with mock.patch.object(dotnet_tools.subprocess, 'run', side_effect=fake_run):
            res = dotnet_tools.ensure_tool(self.repo, 'nx_extract', 'nx-sha', force=True)

        self.assertEqual([c[:2] for c in cmds], [['dotnet', 'publish'], [str(exe), '--source-sha']])
        self.assertTrue(res['rebuilt'])
        self.assertTrue(res['match'])
        self.assertEqual(res['before_sha'], 'nx-sha')
        self.assertEqual(res['after_sha'], 'nx-sha')
        self.assertEqual(res['error'], '')

    def test_ensure_tool_failure_leaves_no_r2r_and_build_ipa_exits(self):
        spec = dotnet_tools.TOOL_SPECS['nx_extract']
        r2r_mark = spec.out_dir(self.repo) / '.r2r'

        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, stdout='', stderr='build failed detail')

        with mock.patch.object(dotnet_tools.subprocess, 'run', side_effect=fake_run):
            res = dotnet_tools.ensure_tool(self.repo, 'nx_extract', 'nx-sha')

        self.assertFalse(r2r_mark.exists())
        self.assertTrue(res['rebuilt'])
        self.assertFalse(res['match'])
        self.assertIn('build failed detail', res['error'])

        with mock.patch.object(build_ipa_windows, 'REPO', self.repo), \
             mock.patch.object(dotnet_tools.subprocess, 'run', side_effect=fake_run):
            with self.assertRaises(SystemExit) as ctx:
                build_ipa_windows._ensure_dotnet_tool('nx_extract', 'nx-sha')
        self.assertIn('[RED] failed to build nx_extract:', str(ctx.exception))
        self.assertIn('build failed detail', str(ctx.exception))

    def test_sync_helper_then_build_ipa_triggers_zero_redundant_rebuilds(self):
        report_path = self.repo / 'rebuild_report.json'
        dotnet_calls = []
        sha_calls = []

        def fake_run(cmd, **kwargs):
            if cmd[0] == 'dotnet':
                dotnet_calls.append(cmd)
                out_dir = Path(cmd[cmd.index('-o') + 1])
                tool_name = out_dir.name
                exe = dotnet_tools.TOOL_SPECS[tool_name].exe_path(self.repo)
                _write_fake_tool(exe, b'r2r-exe', b'r2r-dll')
                return subprocess.CompletedProcess(cmd, 0, stdout='', stderr='')
            if cmd[1:] == ['--source-sha']:
                sha_calls.append(cmd)
                name = Path(cmd[0]).stem
                sha = 'xl-sha-1' if name == 'dmsh_xlate' else 'nx-sha-1'
                return subprocess.CompletedProcess(cmd, 0, stdout=sha + '\n', stderr='')
            raise AssertionError(f'unexpected command: {cmd}')

        with mock.patch.object(sync_helper, '_expected_shas', return_value=('xl-sha-1', 'nx-sha-1')), \
             mock.patch.object(dotnet_tools.subprocess, 'run', side_effect=fake_run):
            rc = sync_helper.cmd_rebuild_tools(self.repo, report_path, force=False)

        self.assertEqual(rc, 0)
        self.assertEqual(len(dotnet_calls), 2)
        self.assertTrue(all(c[:2] == ['dotnet', 'publish'] for c in dotnet_calls))
        self.assertEqual(len(sha_calls), 2)

        report = json.loads(report_path.read_text(encoding='utf-8'))
        self.assertTrue(report['ok'])
        self.assertEqual(set(report['tools']), {'dmsh_xlate', 'nx_extract'})
        for name, expected_sha in (('dmsh_xlate', 'xl-sha-1'), ('nx_extract', 'nx-sha-1')):
            entry = report['tools'][name]
            self.assertEqual(
                set(entry),
                {'exe', 'want_sha', 'before_sha', 'after_sha', 'rebuilt', 'match', 'error'},
            )
            self.assertEqual(entry['want_sha'], expected_sha)
            self.assertIsNone(entry['before_sha'])
            self.assertEqual(entry['after_sha'], expected_sha)
            self.assertTrue(entry['rebuilt'])
            self.assertTrue(entry['match'])
            self.assertEqual(entry['error'], '')
            self.assertTrue((dotnet_tools.TOOL_SPECS[name].out_dir(self.repo) / '.r2r').is_file())
            self.assertTrue(Path(entry['exe']).with_suffix('.sha_cache').is_file())

        # Subsequent build_ipa_windows tool preparation + --prepare-tools check: zero dotnet or --source-sha calls.
        dotnet_calls.clear()
        sha_calls.clear()
        with mock.patch.object(build_ipa_windows, 'REPO', self.repo), \
             mock.patch.object(dotnet_tools.subprocess, 'run', side_effect=fake_run):
            xl_exe = build_ipa_windows._ensure_dotnet_tool('dmsh_xlate', 'xl-sha-1')
            nx_exe = build_ipa_windows._ensure_dotnet_tool('nx_extract', 'nx-sha-1')
            self.assertEqual(dotnet_tools.cached_tool_sha(xl_exe), 'xl-sha-1')
            self.assertEqual(dotnet_tools.cached_tool_sha(nx_exe), 'nx-sha-1')

        self.assertEqual(dotnet_calls, [])
        self.assertEqual(sha_calls, [])

        # Force rebuild in sync_helper with ReadyToRun fallback writes complete JSON report and returns 0.
        force_report = self.repo / 'force_report.json'
        force_cmds = []

        def fake_force_run(cmd, **kwargs):
            force_cmds.append(cmd)
            if cmd[:2] == ['dotnet', 'publish']:
                return subprocess.CompletedProcess(cmd, 1, stdout='', stderr='no r2r')
            if cmd[:2] == ['dotnet', 'build']:
                return subprocess.CompletedProcess(cmd, 0, stdout='', stderr='')
            if cmd[1:] == ['--source-sha']:
                name = Path(cmd[0]).stem
                sha = 'xl-sha-1' if name == 'dmsh_xlate' else 'nx-sha-1'
                return subprocess.CompletedProcess(cmd, 0, stdout=sha + '\n', stderr='')
            raise AssertionError(f'unexpected command: {cmd}')

        with mock.patch.object(sync_helper, '_expected_shas', return_value=('xl-sha-1', 'nx-sha-1')), \
             mock.patch.object(dotnet_tools.subprocess, 'run', side_effect=fake_force_run):
            rc = sync_helper.cmd_rebuild_tools(self.repo, force_report, force=True)

        self.assertEqual(rc, 0)
        frep = json.loads(force_report.read_text(encoding='utf-8'))
        self.assertTrue(frep['ok'])
        for name in ('dmsh_xlate', 'nx_extract'):
            self.assertTrue(frep['tools'][name]['rebuilt'])
            self.assertTrue(frep['tools'][name]['match'])
            self.assertEqual(frep['tools'][name]['error'], '')
        self.assertEqual(
            [c[:2] for c in force_cmds if c[0] == 'dotnet'],
            [['dotnet', 'publish'], ['dotnet', 'build'], ['dotnet', 'publish'], ['dotnet', 'build']],
        )

    def test_sync_helper_returns_nonzero_on_build_failure(self):
        report_path = self.repo / 'fail_report.json'

        def fake_fail(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, stdout='', stderr='compiler error')

        with mock.patch.object(sync_helper, '_expected_shas', return_value=('xl-sha', 'nx-sha')), \
             mock.patch.object(dotnet_tools.subprocess, 'run', side_effect=fake_fail):
            rc = sync_helper.cmd_rebuild_tools(self.repo, report_path, force=False)

        self.assertEqual(rc, 1)
        rep = json.loads(report_path.read_text(encoding='utf-8'))
        self.assertFalse(rep['ok'])
        for name in ('dmsh_xlate', 'nx_extract'):
            self.assertFalse(rep['tools'][name]['match'])
            self.assertIn('compiler error', rep['tools'][name]['error'])


if __name__ == '__main__':
    unittest.main()
