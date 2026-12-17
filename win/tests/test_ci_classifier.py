"""Tests for the .github/workflows/tests.yml path classifier."""
import ast
import io
import os
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / '.github/workflows/tests.yml'

ALL_FALSE = {
    'run_c': 'false',
    'run_ios': 'false',
    'run_gui': 'false',
    'run_tool_linux': 'false',
    'run_tool_mac': 'false',
    'run_coverage': 'false',
    'run_coverage_c': 'false',
    'run_coverage_py': 'false',
}

ALL_TRUE = {k: 'true' for k in ALL_FALSE}


def extract_classifier_source() -> str:
    text = WORKFLOW.read_text(encoding='utf-8')
    m = re.search(r"python3 - <<'PY'\n(.*?)\n[ \t]+PY\b", text, re.DOTALL)
    if m is None:
        raise AssertionError('Could not find embedded Python classifier in .github/workflows/tests.yml')
    return textwrap.dedent(m.group(1))


class TestsWorkflowClassifier(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = extract_classifier_source()
        cls.code = compile(cls.source, str(WORKFLOW), 'exec')

    def _run_classifier(self, files, *, event='pull_request', before='abc123', diff_returncode=0):
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / 'github_output.txt'
            env = {
                'EVENT': event,
                'BEFORE': before,
                'GITHUB_OUTPUT': str(out_file),
            }
            fake_result = subprocess.CompletedProcess(
                args=['git', 'diff', '--name-only'],
                returncode=diff_returncode,
                stdout='\n'.join(files) + ('\n' if files else ''),
                stderr='',
            )
            with mock.patch.dict(os.environ, env, clear=False), \
                 mock.patch.object(subprocess, 'run', return_value=fake_result), \
                 mock.patch('sys.stdout', new_callable=io.StringIO):
                try:
                    exec(self.code, {'__name__': '__main__'})
                except SystemExit as exc:
                    self.assertEqual(exc.code, 0)
            lines = out_file.read_text(encoding='utf-8').splitlines()
            return dict(line.split('=', 1) for line in lines if '=' in line)

    def test_listed_win_only_files_and_workflows_exist(self):
        tree = ast.parse(self.source)
        win_only_files = None
        other_workflows = None
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                if node.targets[0].id == 'win_only_files':
                    win_only_files = ast.literal_eval(node.value)
                elif node.targets[0].id == 'other_workflows':
                    other_workflows = ast.literal_eval(node.value)
        self.assertIsNotNone(win_only_files, 'win_only_files tuple missing in tests.yml classifier')
        self.assertIsNotNone(other_workflows, 'other_workflows tuple missing in tests.yml classifier')
        assert win_only_files is not None and other_workflows is not None
        for rel in win_only_files:
            self.assertTrue((REPO / rel).exists(), f'Listed Windows-only path does not exist: {rel}')
        for wf in (
            '.github/workflows/win-tests.yml',
            '.github/workflows/windows-release.yml',
            '.github/workflows/windows-sync.yml',
        ):
            self.assertIn(wf, other_workflows)
            self.assertIn(wf, win_only_files)
        self.assertTrue((REPO / 'win').is_dir())

    def test_windows_only_paths_skip_all_macos_and_linux_tool_jobs(self):
        win_cases = [
            ['win/build_ipa_windows.py'],
            ['win/tests/test_builder.py', 'win/gui/app.py'],
            ['Setup-Windows.bat'],
            ['Build-IPA-GUI.bat'],
            ['.github/workflows/win-tests.yml'],
            ['.github/workflows/windows-release.yml'],
            ['.github/workflows/windows-sync.yml'],
            ['scripts/package_windows.py'],
            ['scripts/setup_windows.py'],
            ['scripts/benchmark_windows.py'],
            [
                'win/build_ipa_windows.py',
                'Setup-Windows.bat',
                'Build-IPA-GUI.bat',
                '.github/workflows/win-tests.yml',
                'scripts/package_windows.py',
                'scripts/setup_windows.py',
                'scripts/benchmark_windows.py',
            ],
        ]
        for event in ('pull_request', 'push'):
            for files in win_cases:
                with self.subTest(event=event, files=files):
                    self.assertEqual(self._run_classifier(files, event=event), ALL_FALSE)

    def test_mixed_windows_and_dm_c_triggers_macos_jobs(self):
        flags = self._run_classifier(['win/build_ipa_windows.py', 'dm/host/foo.c'])
        self.assertEqual(flags['run_c'], 'true')
        self.assertEqual(flags['run_ios'], 'true')
        self.assertEqual(flags['run_tool_linux'], 'true')
        self.assertEqual(flags['run_tool_mac'], 'true')
        self.assertEqual(flags['run_coverage'], 'true')
        self.assertEqual(flags['run_coverage_c'], 'true')
        self.assertEqual(flags['run_coverage_py'], 'false')

    def test_mixed_windows_and_dm_tools_triggers_tool_and_py_coverage(self):
        flags = self._run_classifier(['win/build_ipa_windows.py', 'dm/tools/foo.py'])
        self.assertEqual(flags['run_c'], 'false')
        self.assertEqual(flags['run_ios'], 'false')
        self.assertEqual(flags['run_tool_linux'], 'true')
        self.assertEqual(flags['run_tool_mac'], 'true')
        self.assertEqual(flags['run_coverage'], 'true')
        self.assertEqual(flags['run_coverage_c'], 'false')
        self.assertEqual(flags['run_coverage_py'], 'true')

    def test_mixed_windows_and_non_windows_script_triggers_tools_and_coverage(self):
        flags = self._run_classifier(['scripts/package_windows.py', 'scripts/build_ipa_from_nsp.py'])
        self.assertEqual(flags['run_c'], 'false')
        self.assertEqual(flags['run_ios'], 'false')
        self.assertEqual(flags['run_tool_linux'], 'true')
        self.assertEqual(flags['run_tool_mac'], 'true')
        self.assertEqual(flags['run_coverage'], 'true')
        self.assertEqual(flags['run_coverage_py'], 'true')

    def test_readme_still_runs_tool_tests(self):
        flags = self._run_classifier(['README.md'])
        self.assertEqual(flags['run_c'], 'false')
        self.assertEqual(flags['run_ios'], 'false')
        self.assertEqual(flags['run_tool_linux'], 'true')
        self.assertEqual(flags['run_tool_mac'], 'true')
        self.assertEqual(flags['run_coverage'], 'false')

    def test_workflow_dispatch_and_unreachable_base_fall_back_to_all_on(self):
        self.assertEqual(self._run_classifier(['win/build_ipa_windows.py'], event='workflow_dispatch'), ALL_TRUE)
        self.assertEqual(
            self._run_classifier(['win/build_ipa_windows.py'], event='push', before='0' * 40),
            ALL_TRUE,
        )
        self.assertEqual(
            self._run_classifier(['win/build_ipa_windows.py'], diff_returncode=128),
            ALL_TRUE,
        )


if __name__ == '__main__':
    unittest.main()
