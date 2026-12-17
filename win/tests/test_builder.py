"""Library, GUI queue, setup and release checks. No game data, keys or network required."""
from email.message import Message
import hashlib
import importlib.util
from importlib.machinery import SourceFileLoader
import io
import json
import lzma
import os
from pathlib import Path
import plistlib
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import unittest
from unittest import mock
import urllib.error
import zipfile
import zlib

WIN = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(WIN), str(WIN / 'sdk'), str(WIN.parent / 'scripts')]
import doctor
import extract_xip
import freshness
import library
import package_windows
import setup_windows
import updates


class Builder(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.path = self.root / 'library.json'
        self.lib = library.Library(self.path)
        self.base = self.root / 'Base [0100000000000000].nsp'
        self.update = self.root / 'Update [0100000000000800] [v65536].nsp'

    def test_persistent_snapshot_and_history(self):
        game = self.lib.remember(library.selection([self.update, self.base], {'mods_enabled': False, 'keys': 'private'}))
        self.assertEqual(game['title_id'], '0100000000000000')
        self.assertEqual(game['version'], 'v65536')
        self.assertEqual(game['id'], library.key([self.base, self.update]))
        self.lib.enqueue(game)
        game['options']['mods_enabled'] = True
        self.lib.save()
        lib = library.Library(self.path)
        self.assertNotIn('private', self.path.read_text())
        self.assertFalse(lib.queue[0]['options']['mods_enabled'])
        with self.assertRaises(ValueError): lib.enqueue(game)
        lib.finish(lib.queue[0], 'Ready', 70, [], 'output.ipa', queued=True)
        lib.finish(game, 'Failed', 1, [])
        self.assertEqual(lib.estimate(game['id'], 20), 50)
        self.assertFalse(lib.queue)
        self.assertTrue(lib.games[game['id']]['options']['mods_enabled'])
        self.assertFalse(lib.history[1]['options']['mods_enabled'])

    def test_selection_and_output_conflicts(self):
        for files in ([self.base, 'other.nup'], [self.base, 'other [0100000000001000].nsp'],
                      [self.base, self.root / 'other' / self.base.name]):
            with self.assertRaises(ValueError): library.selection(files, {})
        opts = {'out': str(self.root / 'custom.ipa')}
        self.lib.enqueue(library.selection([self.base], opts))
        with self.assertRaises(ValueError): self.lib.enqueue(library.selection(['other.nup'], opts))

    def test_staged_copy_reuse_and_protection(self):
        self.base.write_bytes(b'old')
        self.update.touch()
        with mock.patch.object(os, 'link', side_effect=OSError):
            folder, copied = library.stage_folder([self.base])
            self.assertEqual(copied, [self.base.name])
            self.assertEqual(library.stage_folder([self.base]), (folder, []))
            self.base.write_bytes(b'new')
            os.utime(self.base, (1234567890, 1234567890))
            library.stage_folder([self.base])
            target = folder / self.base.name
            self.assertEqual(target.read_bytes(), b'new')
            target.write_bytes(b'unrelated file')
            with self.assertRaises(OSError): library.stage_folder([self.base])
            self.assertEqual(target.read_bytes(), b'unrelated file')
        self.assertEqual(library.stage_folder([self.base, self.update]), (self.root, None))

    def test_cache_allowlist_and_busy_database(self):
        game = library.selection([self.base], {})
        game['build'] = str(self.root / (game['title_id'] + '_build'))
        db = Path(game['build']) / 'shader/cache/cas-abcdef012345.db'
        obj = self.root / 'build/obj/file-123456abcdef.o'
        for p in (db, obj):
            p.parent.mkdir(parents=True)
            p.touch()
        self.base.touch()
        wal = Path(str(db) + '-wal')
        wal.touch()
        library.clear_cache([game], [obj, db, self.base], self.root)
        self.assertFalse(obj.exists())
        self.assertTrue(db.exists() and self.base.exists())
        wal.unlink()
        library.clear_cache([game], [db], self.root)
        self.assertFalse(db.exists())

    def test_setup_groups_tools_and_excludes_apple(self):
        rows = [dict(name=n, ok=False) for n in ('LLVM clang (20+)', 'ld64.lld (LLVM Mach-O linker)',
                                                 'iPhoneOS SDK', 'python module PIL')]
        commands = list(setup_windows.plan(rows))
        self.assertEqual(len(commands), 2)
        self.assertIn('pillow', commands[0])
        self.assertIn('LLVM.LLVM', commands[1])

    def test_setup_refresh_path_includes_llvm_and_vulkan(self):
        pf = self.root / 'Program Files'
        la = self.root / 'LocalAppData'
        dotnet = pf / 'dotnet'
        llvm = pf / 'LLVM' / 'bin'
        winget = la / 'Microsoft' / 'WinGet' / 'Links'
        vk_old = self.root / 'VulkanSDK' / '1.3.280.0' / 'Bin'
        vk_new = self.root / 'VulkanSDK' / '1.4.304.0' / 'Bin'
        for d in (dotnet, llvm, winget, vk_old, vk_new):
            d.mkdir(parents=True)
        env = {'ProgramFiles': str(pf), 'LOCALAPPDATA': str(la), 'PATH': '/existing/bin'}
        with mock.patch.dict(os.environ, env, clear=True):
            setup_windows._refresh_path(vulkan_glob=str(self.root / 'VulkanSDK' / '*' / 'Bin'))
            parts = os.environ['PATH'].split(os.pathsep)
            self.assertEqual(parts, [str(dotnet), str(llvm), str(winget), str(vk_new), str(vk_old), '/existing/bin'])
            # Second refresh does not duplicate entries
            setup_windows._refresh_path(vulkan_glob=str(self.root / 'VulkanSDK' / '*' / 'Bin'))
            self.assertEqual(os.environ['PATH'].split(os.pathsep), parts)

    def test_setup_semantic_exit_codes_and_preview(self):
        import io
        base_ok = [
            {'name': 'Python 3.12+', 'ok': True, 'detail': '3.14', 'how': '', 'required': True, 'manual': False},
            {'name': 'LLVM clang (20+)', 'ok': True, 'detail': '20.1', 'how': '', 'required': True, 'manual': False},
            {'name': 'python module PIL', 'ok': False, 'detail': '', 'how': 'pip', 'required': False, 'manual': False},
            {'name': 'iPhoneOS SDK 26+', 'ok': True, 'detail': 'sdk', 'how': 'xip', 'required': True, 'manual': True},
            {'name': 'Metal compiler (iphoneos)', 'ok': True, 'detail': 'm', 'how': 'metal', 'required': True, 'manual': True},
            {'name': 'Metal compiler (macosx)', 'ok': True, 'detail': 'm', 'how': 'metal', 'required': True, 'manual': True},
        ]
        apple_missing = [dict(r, ok=not r['manual']) if r['required'] else dict(r) for r in base_ok]
        auto_missing = [dict(r, ok=False) if r['name'] == 'LLVM clang (20+)' else dict(r) for r in apple_missing]

        def run_main(argv, check_seq, run_rc=0):
            buf = io.StringIO()
            with mock.patch.object(os, 'name', 'nt'), \
                 mock.patch.object(sys, 'argv', ['setup_windows.py', *argv]), \
                 mock.patch.object(setup_windows.doctor, 'checks', side_effect=check_seq), \
                 mock.patch.object(setup_windows.doctor, 'clear_caches') as clear_mock, \
                 mock.patch.object(setup_windows, '_refresh_path'), \
                 mock.patch.object(setup_windows.shutil, 'which', return_value=None), \
                 mock.patch.object(setup_windows.subprocess, 'run', return_value=subprocess.CompletedProcess([], run_rc)), \
                 mock.patch.object(sys, 'stdout', buf):
                rc = setup_windows.main()
            return rc, buf.getvalue(), clear_mock

        # Preview mode exits 0 and prints Apple download notices
        rc, out, clear_mock = run_main([], [apple_missing])
        self.assertEqual(rc, 0)
        self.assertIn('Apple download required -', out)
        self.assertIn('Preview only.', out)
        clear_mock.assert_not_called()

        # --apply with all required checks passing -> exit 0
        rc, out, clear_mock = run_main(['--apply'], [base_ok, base_ok])
        self.assertEqual(rc, 0)
        clear_mock.assert_called_once()

        # --apply with only manual Apple tools missing -> exit 2
        rc, out, clear_mock = run_main(['--apply'], [apple_missing, apple_missing])
        self.assertEqual(rc, 2)
        self.assertIn('Automated setup complete.', out)
        clear_mock.assert_called_once()

        # --apply when an install step fails -> exit 1 even if only Apple tools remain missing
        rc, out, clear_mock = run_main(['--apply'], [apple_missing, apple_missing], run_rc=1)
        self.assertEqual(rc, 1)
        self.assertIn('Setup could not complete these steps -', out)

        # --apply when all commands succeed but a required automated tool is still missing -> exit 1
        rc, out, clear_mock = run_main(['--apply'], [auto_missing, auto_missing], run_rc=0)
        self.assertEqual(rc, 1)
        self.assertIn('LLVM clang (20+)', out)

    def test_setup_windows_bat_guards_winget_and_handles_exit_code_2(self):
        bat = (WIN.parent / 'Setup-Windows.bat').read_text(encoding='utf-8')
        lines = [line.strip() for line in bat.splitlines()]
        where_idx = next(i for i, l in enumerate(lines) if l.lower().startswith('where winget'))
        install_idx = next(i for i, l in enumerate(lines) if l.lower().startswith('winget install'))
        self.assertLess(where_idx, install_idx)
        self.assertIn('App Installer', bat)

        fin_idx = lines.index(':finished')
        fin_block = lines[fin_idx:]
        el3_idx = next(i for i, l in enumerate(fin_block) if l.lower().startswith('if errorlevel 3'))
        el2_idx = next(i for i, l in enumerate(fin_block) if l.lower().startswith('if errorlevel 2'))
        el1_idx = next(i for i, l in enumerate(fin_block) if l.lower().startswith('if errorlevel 1'))
        self.assertLess(el3_idx, el2_idx)
        self.assertLess(el2_idx, el1_idx)

        manual_idx = lines.index(':manual_only')
        next_label = next(i for i in range(manual_idx + 1, len(lines)) if lines[i].startswith(':'))
        manual_block = '\n'.join(lines[manual_idx:next_label])
        self.assertIn('Automated setup complete', manual_block)
        self.assertIn('Build-IPA-GUI.bat', manual_block)
        self.assertIn('exit /b 0', manual_block)

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_maintenance_exit_codes(self):
        gui, app = self._make_gui_app()
        rechecks = []
        app._recheck_doctor = lambda: rechecks.append(True)

        def pump_code(rc):
            app.log.configure(state='normal')
            app.log.delete('1.0', 'end')
            app.log.configure(state='disabled')
            app.maintenance = True
            app.q.put(('maintenance', rc))
            deadline = time.monotonic() + 2
            while app.maintenance and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            text = app.log.get('1.0', 'end').strip()
            tags = {tag for tag in ('ok', 'pink', 'red') if app.log.tag_ranges(tag)}
            return text, tags

        text0, tags0 = pump_code(0)
        self.assertEqual(text0, 'Setup complete.')
        self.assertEqual(tags0, {'ok'})

        text2, tags2 = pump_code(2)
        self.assertIn('Automated setup complete', text2)
        self.assertIn('Toolchain Check', text2)
        self.assertEqual(tags2, {'pink'})

        text1, tags1 = pump_code(1)
        self.assertIn('Setup needs attention (exit 1)', text1)
        self.assertEqual(tags1, {'red'})
        self.assertEqual(len(rechecks), 3)

    def test_dependency_drive_letter_spaces_and_missing_file(self):
        import build_app
        header = self.root / 'some header.h'
        header.touch()
        obj = self.root / 'code.o'
        obj.touch()
        escaped = str(header).replace(' ', '\\ ')
        obj.with_suffix('.d').write_text(f'C:/cache/code.o: {escaped}\n')
        self.assertFalse(build_app.dep_newer(obj, {}))
        header.unlink()
        self.assertTrue(build_app.dep_newer(obj, {}))

    def test_metal_cache_edit_corruption_and_sdk_invalidation(self):
        script = WIN.parent / 'dm/gfx/tools/host_msl.py'
        sources = [self.root / name for name in ('one.metal', 'two.metal')]
        for src in sources: src.write_text(src.stem)
        output, cache = self.root / 'generated.h', self.root / 'cache'
        compiled = []
        sdk = 'v1'
        def xcrun(cmd, **kwargs):
            if '-o' in cmd:
                src = Path(cmd[-1])
                compiled.append(src)
                Path(cmd[cmd.index('-o') + 1]).write_bytes(b'MTLB' + src.read_bytes())
            text = sdk if cmd[-1] == '--show-sdk-build-version' else 'test'
            return subprocess.CompletedProcess(cmd, 0, stdout=text)
        def build():
            compiled.clear()
            argv = [str(script), '--sdk', 'iphoneos', str(output), *map(str, sources)]
            with mock.patch.object(sys, 'argv', argv), mock.patch.object(subprocess, 'run', xcrun), \
                 mock.patch.dict(os.environ, NXW_HOST_MSL_CACHE=str(cache)):
                runpy.run_path(str(script))
        build()
        self.assertCountEqual(compiled, sources)
        sources[0].write_text('edited')
        build()
        self.assertEqual(compiled, sources[:1])
        expected = output.read_bytes()
        output.unlink()
        for p in cache.glob('*.metalcache'):
            if p.read_bytes().endswith(b'MTLBtwo'): p.write_bytes(b'bad')
        build()
        self.assertEqual(compiled, sources[1:])
        self.assertEqual(output.read_bytes(), expected)
        sdk = 'v2'
        build()
        self.assertCountEqual(compiled, sources)

    def test_release_archive_and_portable_checksum(self):
        tag = 'win-v2.3.4'
        with mock.patch.object(package_windows, 'files', return_value=['Setup-Windows.bat']):
            package_windows.package(tag, self.root)
        archive = self.root / f'NXNative-{tag}.zip'
        with zipfile.ZipFile(archive) as z:
            self.assertEqual(z.read(f'{archive.stem}/win/VERSION'), (tag + '\n').encode())
            self.assertIn(f'{archive.stem}/Setup-Windows.bat', z.namelist())
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.assertEqual(archive.with_suffix('.zip.sha256').read_bytes(),
                         f'{digest}  {archive.name}\n'.encode('ascii'))

    def test_update_channels(self):
        releases = [{'tag_name': 'win-v2.10.0'}, {'tag_name': 'win-v3.0.0', 'prerelease': True},
                    {'tag_name': 'v9.0.0'}, {'tag_name': 'win-v2.9.9'}]
        with mock.patch.object(updates, 'installed', return_value='win-v2.9.0'), mock.patch.object(updates, 'fetch', return_value=releases):
            res = updates.check()
            self.assertEqual(res.status, 'available')
            self.assertTrue(res.url.endswith('/win-v2.10.0'))
            self.assertEqual(res.local, 'Release win-v2.9.0')
        with mock.patch.object(updates, 'installed', return_value='win-v2.10.0'), mock.patch.object(updates, 'fetch', return_value=releases):
            res = updates.check()
            self.assertEqual(res.status, 'current')
            self.assertEqual(res.url, '')
            self.assertEqual(res.local, 'Release win-v2.10.0')
        sha = 'a' * 40
        with mock.patch.object(updates, 'installed', return_value=sha), mock.patch.object(updates, 'fetch', return_value={'ahead_by': 3}):
            res = updates.check()
            self.assertEqual(res.status, 'available')
            self.assertTrue(res.url.endswith(f'/compare/{sha}...main'))
            self.assertIn('3 new commit', res.message)
            self.assertEqual(res.local, f'Git checkout ({sha[:8]})')
        with mock.patch.object(updates, 'installed', return_value=sha), mock.patch.object(updates, 'fetch', return_value={'ahead_by': 0}):
            res = updates.check()
            self.assertEqual(res.status, 'current')
            self.assertEqual(res.url, '')
            self.assertEqual(res.local, f'Git checkout ({sha[:8]})')
        with mock.patch.object(updates, 'installed', return_value=''), mock.patch.object(updates, 'fetch') as fetch_mock:
            res = updates.check()
            fetch_mock.assert_not_called()
            self.assertEqual(res.status, 'unknown')
            self.assertEqual(res.url, updates.RELEASES_URL)
            self.assertIn('no version stamp', res.message.lower())
            self.assertIn('Source ZIP', res.local)

        err_403 = urllib.error.HTTPError('https://api.github.com', 403, 'Forbidden', Message(), None)
        with mock.patch.object(updates, 'installed', return_value='win-v2.9.0'), mock.patch.object(updates, 'fetch', side_effect=err_403):
            res = updates.check()
            self.assertEqual(res.status, 'error')
            self.assertEqual(res.url, updates.RELEASES_URL)
            self.assertIn('rate limit', res.message.lower())
            self.assertNotIn('HTTPError', res.message)

        err_404 = urllib.error.HTTPError('https://api.github.com', 404, 'Not Found', Message(), None)
        with mock.patch.object(updates, 'installed', return_value=sha), mock.patch.object(updates, 'fetch', side_effect=err_404):
            res = updates.check()
            self.assertEqual(res.status, 'error')
            self.assertEqual(res.url, updates.RELEASES_URL)
            self.assertIn('local commit', res.message.lower())

        err_url = urllib.error.URLError('nodename nor servname provided')
        with mock.patch.object(updates, 'installed', return_value='win-v2.9.0'), mock.patch.object(updates, 'fetch', side_effect=err_url):
            res = updates.check()
            self.assertEqual(res.status, 'error')
            self.assertEqual(res.url, updates.RELEASES_URL)
            self.assertIn('connect', res.message.lower())

        for timeout_exc in (TimeoutError('timed out'), urllib.error.URLError(TimeoutError('timed out'))):
            with mock.patch.object(updates, 'installed', return_value='win-v2.9.0'), mock.patch.object(updates, 'fetch', side_effect=timeout_exc):
                res = updates.check()
                self.assertEqual(res.status, 'error')
                self.assertEqual(res.url, updates.RELEASES_URL)
                self.assertIn('timed out', res.message.lower())

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_queue_survives_failure_and_pauses_on_cancel(self):
        spec = importlib.util.spec_from_loader('gui_test', SourceFileLoader('gui_test', str(WIN / 'gui.pyw')))
        assert spec is not None and spec.loader is not None
        gui: Any = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gui)
        gui.STATE, gui.SETTINGS = self.root, self.root / 'settings.json'
        library.save(gui.SETTINGS, {'check_updates': False})
        gui.App._doctor = lambda app: None
        gui.enable_file_drop = lambda *a: None
        app = gui.App()
        self.addCleanup(app.destroy)
        app.withdraw()
        jobs = []
        for i in range(4):
            path = self.root / f'Example{i}.nup'
            path.touch()
            app._new_game()
            app.files = [str(path)]
            app.mods_enabled_var.set(bool(i))
            app.achievements_var.set(not i)
            app._remember(True)
            jobs.append(app.library.queue[-1])
        release = threading.Event()
        self.addCleanup(release.set)
        def fake_process(*args, **kwargs):
            i = len(envs)
            envs.append(kwargs['env'])
            proc = mock.Mock()
            proc.stdout = [json.dumps(dict(ev='stage_end', name='Compile', elapsed=2, ok=bool(i))),
                           json.dumps(dict(ev='say', msg='done: game.ipa' if i else '[RED] compile failed'))]
            proc.wait.return_value = 0 if i else 1
            if i == 2: proc.wait.side_effect = lambda: int(release.wait(10))
            return proc
        envs = []
        with mock.patch.object(gui.subprocess, 'Popen', side_effect=fake_process):
            app.running_queue = True
            app._next()
            deadline = time.monotonic() + 5
            while len(envs) < 3 and time.monotonic() < deadline:
                app.update()
                if len(envs) >= 3: break
                time.sleep(.01)
            self.assertEqual([h['status'] for h in app.library.history], ['Ready', 'Failed'])
            self.assertEqual(app.library.history[1]['error'], 'compile failed')
            self.assertEqual([e['NXW_MODS_ENABLED'] for e in envs[:2]], ['0', '1'])
            self.assertEqual([e['NXW_ACHIEVEMENTS'] for e in envs[:2]], ['1', '0'])
            self.assertEqual(app.current['id'], jobs[2]['id'])
            app.proc.poll.return_value = None
            with mock.patch.object(gui.subprocess, 'run'), mock.patch.object(os, 'getpgid', create=True), mock.patch.object(os, 'killpg', create=True):
                app._cancel(stop_queue=True)
            release.set()
            while len(app.library.history) < 3 and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertFalse(app.running_queue)
            self.assertEqual(app.library.history[0]['status'], 'Cancelled')
            self.assertEqual(app.library.queue, jobs[2:])

    def _make_gui_app(self):
        spec = importlib.util.spec_from_loader('gui_test', SourceFileLoader('gui_test', str(WIN / 'gui.pyw')))
        assert spec is not None and spec.loader is not None
        gui: Any = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gui)
        gui.STATE, gui.SETTINGS = self.root, self.root / 'settings.json'
        library.save(gui.SETTINGS, {'check_updates': False})
        gui.App._doctor = lambda app: None
        gui.enable_file_drop = lambda *a: None
        app = gui.App()
        def _cleanup_app():
            try:
                if app.winfo_exists():
                    app.destroy()
            except Exception:
                pass
        self.addCleanup(_cleanup_app)
        app.withdraw()
        return gui, app

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_start_stages_off_ui_thread_and_handles_error_and_cancel(self):
        gui, app = self._make_gui_app()
        self.base.write_bytes(b'game')
        keys = self.root / 'prod.keys'
        keys.write_text('key=0\n')
        app.files = [str(self.base)]
        app.keys = str(keys)
        main_tid = threading.get_ident()

        # 1. Successful off-thread staging -> Popen launched via _pump
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        stage_threads = []
        staged_dir = self.root / 'staged'
        staged_dir.mkdir()

        def fake_stage(files):
            stage_threads.append(threading.get_ident())
            entered.set()
            release.wait(5)
            return staged_dir, [self.base.name]

        popen_cmds = []
        def fake_popen(cmd, **kwargs):
            popen_cmds.append(cmd)
            proc = mock.Mock()
            proc.stdout = [json.dumps(dict(ev='say', msg='done: game.ipa'))]
            proc.wait.return_value = 0
            return proc

        with mock.patch.object(gui.library, 'stage_folder', side_effect=fake_stage), \
             mock.patch.object(gui.subprocess, 'Popen', side_effect=fake_popen), \
             mock.patch.object(gui.messagebox, 'askyesno') as askyesno:
            started = app._start()
            self.assertTrue(started)
            self.assertTrue(app.staging)
            self.assertIsNone(app.proc)
            self.assertEqual(app.btn.label, 'Staging game files…')
            self.assertTrue(entered.wait(2))
            self.assertNotEqual(stage_threads[-1], main_tid)
            # Overlapping actions are guarded while staging
            self.assertIsNone(app._start())
            app._setup()
            askyesno.assert_not_called()
            release.set()
            deadline = time.monotonic() + 5
            while (app.staging or not popen_cmds or not app.library.history) and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertFalse(app.staging)
            self.assertEqual(len(popen_cmds), 1)
            self.assertIn(str(staged_dir), popen_cmds[0])
            self.assertEqual(app.library.history[0]['status'], 'Ready')

        # 2. Staging error pauses queue and shows error without launching Popen
        app.running_queue = True
        with mock.patch.object(gui.library, 'stage_folder', side_effect=OSError('disk full')), \
             mock.patch.object(gui.subprocess, 'Popen') as popen_mock, \
             mock.patch.object(gui.messagebox, 'showerror') as showerror:
            self.assertTrue(app._start(queued=True))
            deadline = time.monotonic() + 5
            while app.staging and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertFalse(app.staging)
            self.assertFalse(app.running_queue)
            popen_mock.assert_not_called()
            showerror.assert_called_once()
            self.assertIn('disk full', showerror.call_args[0][1])

        # 3. Cancelling during staging aborts before Popen is launched
        entered.clear()
        release.clear()
        app.running_queue = True
        with mock.patch.object(gui.library, 'stage_folder', side_effect=fake_stage), \
             mock.patch.object(gui.subprocess, 'Popen') as popen_mock:
            self.assertTrue(app._start(queued=True))
            self.assertTrue(entered.wait(2))
            app._cancel(stop_queue=True)
            self.assertTrue(app.cancelled)
            self.assertFalse(app.running_queue)
            release.set()
            deadline = time.monotonic() + 5
            while app.staging and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertFalse(app.staging)
            self.assertFalse(app.cancelled)
            popen_mock.assert_not_called()

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_cache_async_zero_stat_on_select_and_allowlist_safety(self):
        gui, app = self._make_gui_app()
        self.base.write_bytes(b'keep-me')
        game = app.library.remember(library.selection([self.base], {}))
        game['build'] = str(self.root / (game['title_id'] + '_build'))
        obj1 = self.root / 'build/obj/a-123456abcdef.o'
        obj2 = self.root / 'build/obj/b-123456abcdef.o'
        shader = Path(game['build']) / 'shader/cache/cas-abcdef012345.db'
        for p, size in ((obj1, 1024 * 1024), (obj2, 2 * 1024 * 1024), (shader, 512 * 1024)):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b'x' * size)
        missing = self.root / 'build/obj/gone-123456abcdef.o'

        main_tid = threading.get_ident()
        scan_threads = []
        clear_threads = []
        orig_groups = library.cache_groups
        orig_clear = library.clear_cache

        def wrapped_groups(games, win=self.root):
            scan_threads.append(threading.get_ident())
            for title, files in orig_groups(games, win):
                if title == 'Shared compiler objects' and files:
                    yield title, files + [missing]
                else:
                    yield title, files

        def wrapped_clear(games, selected):
            clear_threads.append(threading.get_ident())
            return orig_clear(games, selected + [self.base], self.root)

        with mock.patch.object(gui.library, 'cache_groups', side_effect=wrapped_groups), \
             mock.patch.object(gui.library, 'clear_cache', side_effect=wrapped_clear):
            win = app._cache()
            listbox = next(w for w in win.winfo_children() if w.winfo_class() == 'Listbox')
            labels = [w for w in win.winfo_children() if w.winfo_class() == 'Label']
            info_lbl = labels[-1]
            clear_btn = next(w for w in win.winfo_children() if isinstance(w, gui.Ghost))

            deadline = time.monotonic() + 5
            while listbox.size() < 2 and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)

            self.assertEqual(listbox.size(), 2)
            self.assertTrue(scan_threads and scan_threads[0] != main_tid)
            self.assertIn('3.5 MB total', info_lbl.cget('text'))

            # Selection clicks must trigger zero Path.stat calls
            stat_calls = []
            orig_stat = Path.stat
            def counting_stat(p, *a, **kw):
                stat_calls.append(p)
                return orig_stat(p, *a, **kw)

            with mock.patch.object(Path, 'stat', counting_stat):
                listbox.selection_set(0)
                listbox.event_generate('<<ListboxSelect>>')
                app.update()
                listbox.selection_set(1)
                listbox.event_generate('<<ListboxSelect>>')
                app.update()
            self.assertEqual(stat_calls, [])
            self.assertIn('3.5 MB selected', info_lbl.cget('text'))

            # Clear runs off the UI thread, deletes only allowlisted cache files, and rescans
            with mock.patch.object(gui.messagebox, 'askyesno', return_value=True):
                clear_btn.command()
                deadline = time.monotonic() + 5
                while (not clear_threads or '0.0 MB total' not in info_lbl.cget('text')) and time.monotonic() < deadline:
                    app.update()
                    time.sleep(.01)
            self.assertTrue(clear_threads and clear_threads[0] != main_tid)
            self.assertFalse(obj1.exists() or obj2.exists() or shader.exists())
            self.assertTrue(self.base.exists())
            self.assertIn('0.0 MB total', info_lbl.cget('text'))
            win.destroy()

        # Closing the cache dialog mid-scan must not raise TclError
        scan_started = threading.Event()
        scan_release = threading.Event()
        self.addCleanup(scan_release.set)
        def slow_groups(games):
            scan_started.set()
            scan_release.wait(5)
            return [('Shared compiler objects', [self.base])]

        with mock.patch.object(gui.library, 'cache_groups', side_effect=slow_groups):
            win2 = app._cache()
            self.assertTrue(scan_started.wait(2))
            win2.destroy()
            scan_release.set()
            time.sleep(.05)
            app.update()

    def test_build_ipa_gui_bat_discovers_python_312_plus_and_has_recovery(self):
        text = (WIN.parent / 'Build-IPA-GUI.bat').read_text(encoding='utf-8')
        self.assertNotIn('start "" pythonw ', text)
        self.assertIn('sys.version_info >= (3, 12)', text)
        self.assertIn('import tkinter', text)
        self.assertIn('(-3.14 -3.13 -3.12 -3)', text)
        self.assertIn('start "" pyw %~1 "%GUI%"', text)
        for folder in (
            r'%LocalAppData%\Programs\Python\Python314',
            r'%LocalAppData%\Programs\Python\Python313',
            r'%LocalAppData%\Programs\Python\Python312',
            r'%ProgramFiles%\Python314',
            r'%ProgramFiles%\Python313',
            r'%ProgramFiles%\Python312',
        ):
            self.assertIn(folder, text)
        self.assertIn('where python', text)
        self.assertIn(r'%LocalAppData%\Microsoft\WindowsApps', text)
        self.assertIn('pythonw.exe', text)
        fail_idx = text.index(':fail')
        fail_block = text[fail_idx:]
        self.assertIn('Setup-Windows.bat', fail_block)
        self.assertIn('pause', fail_block)
        self.assertIn('exit /b 1', fail_block)

        check_line = next(line for line in text.splitlines() if line.startswith('set "PY_CHECK='))
        expr = check_line.split('=', 1)[1].rstrip('"')
        res = subprocess.run([sys.executable, '-c', expr], capture_output=True, text=True)
        expected = 0 if sys.version_info >= (3, 12) and importlib.util.find_spec('tkinter') else 1
        self.assertEqual(res.returncode, expected)

    def test_setup_windows_bat_accepts_python_312_plus_before_winget(self):
        text = (WIN.parent / 'Setup-Windows.bat').read_text(encoding='utf-8')
        self.assertNotIn('sys.version_info[:2] != (3,14)', text)
        self.assertIn('sys.version_info >= (3, 12)', text)
        self.assertIn('import tkinter', text)
        self.assertIn('(-3.14 -3.13 -3.12 -3)', text)
        self.assertIn(r'%LocalAppData%\Microsoft\WindowsApps', text)
        find_idx = text.index('call :find_python')
        winget_idx = text.index('winget install --id Python.Python.3.14')
        self.assertLess(find_idx, winget_idx)
        fail_block = text[text.index(':fail'):]
        self.assertIn('pause', fail_block)
        self.assertIn('exit /b 1', fail_block)

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_step_03_and_step_04_split_plain_copy_and_drop(self):
        gui, app = self._make_gui_app()

        def widget_texts(root):
            texts = []
            for w in root.winfo_children():
                try:
                    t = w.cget('text')
                    if t:
                        texts.append(str(t))
                except Exception:
                    pass
                texts.extend(widget_texts(w))
            return texts

        # Step 03 contains only packaging, memory limit, and output controls
        c3_texts = widget_texts(app.c3)
        c3_joined = '\n'.join(c3_texts)
        for expected in ('Package', 'Single IPA', 'App + RomFS.img', 'Increased Memory Limit', 'Change'):
            self.assertIn(expected, c3_joined)
        for forbidden in ('App name', 'Mods folder', 'Bundle ID', 'Developer options', 'Advanced options'):
            self.assertNotIn(forbidden, c3_joined)

        # Step 04 Customize & features is separate and collapsed by default
        self.assertFalse(app.adv_open)
        self.assertFalse(app.dev_open)
        self.assertEqual(app.adv.winfo_manager(), '')
        self.assertEqual(app.dev.winfo_manager(), '')
        c4_texts = widget_texts(app.c4)
        c4_joined = '\n'.join(c4_texts)
        for expected in (
            'Customize & features', 'App identity', 'App name', 'Language', 'Custom icon',
            'Gameplay', 'Mods folder', 'Apply mods', 'Enable achievements', 'View catalog',
            'Show FPS counter in game', 'Developer options', 'Bundle ID',
            'Minimum iOS shader target', 'Keep Auto', 'Rebuild compiler cache once',
            'Manage compile cache',
        ):
            self.assertIn(expected, c4_joined)

        # No visible UI label contains raw CLI flags or unexplained jargon
        all_texts = '\n'.join(widget_texts(app))
        for jargon in ('--clean-obj', 'PSO', 'TotK', 'entitlement', 'SideInstaller'):
            self.assertNotIn(jargon, all_texts)

        # Toggle Step 04 and nested Developer options
        app._toggle_adv()
        self.assertTrue(app.adv_open)
        self.assertEqual(app.adv.winfo_manager(), 'pack')
        self.assertEqual(app.dev.winfo_manager(), '')
        app._toggle_dev()
        self.assertTrue(app.dev_open)
        self.assertEqual(app.dev.winfo_manager(), 'pack')

        # Drag-and-drop custom icon works when Step 04 is expanded and is ignored when collapsed
        icon_file = self.root / 'custom_icon.png'
        icon_file.write_bytes(b'\x89PNG\r\n\x1a\n')
        app._toggle_adv()
        self.assertFalse(app.adv_open)
        app._on_drop([str(icon_file)])
        self.assertEqual(app.icon_var.get(), '')
        app._toggle_adv()
        self.assertTrue(app.adv_open)
        app._on_drop([str(icon_file)])
        self.assertEqual(app.icon_var.get(), str(icon_file))

        # Sideloading copy is consistent across intro log, Step 03, and completion hints
        intro_text = app.log.get('1.0', 'end')
        for text_block in (intro_text, c3_joined):
            self.assertIn('Impactor', text_block)
            self.assertIn('AltStore Classic 2.2+', text_block)

        ipa = self.root / 'TestGame.ipa'
        ipa.write_bytes(b'ipa')
        app.warn = []
        app.current = library.selection([self.base], {})
        app.out_ipa = str(ipa)
        app.split = False
        app._done(0)
        self.assertIn('Impactor', app.res_hint.cget('text'))
        self.assertIn('AltStore Classic 2.2+', app.res_hint.cget('text'))

        data_dir = self.root / 'TestGame-data'
        data_dir.mkdir()
        app.warn = []
        app.current = library.selection([self.base], {})
        app.out_ipa = str(ipa)
        app.split = True
        app._done(0)
        self.assertIn('Impactor', app.res_hint.cget('text'))
        self.assertIn('AltStore Classic 2.2+', app.res_hint.cget('text'))

        # Save/load round-trip preserves all option keys in library.DEFAULTS
        self.base.write_bytes(b'game')
        app.files = [str(self.base)]
        app.app_name_var.set('Custom Title')
        app.bundle_id_var.set('org.example.custom')
        app.pso_min_var.set('26.0')
        app.show_fps_var.set(False)
        app.mods_enabled_var.set(False)
        app.achievements_var.set(False)
        app._remember(False)
        saved = app.library.games[library.key(app.files)]
        self.assertEqual(set(saved['options'].keys()), set(library.DEFAULTS.keys()))
        app._new_game()
        app._load_game(saved)
        self.assertEqual(app.app_name_var.get(), 'Custom Title')
        self.assertEqual(app.bundle_id_var.get(), 'org.example.custom')
        self.assertEqual(app.pso_min_var.get(), '26.0')
        self.assertFalse(app.show_fps_var.get())
        self.assertFalse(app.mods_enabled_var.get())
        self.assertFalse(app.achievements_var.get())

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_updates_dialog_states_and_startup_toggle(self):
        gui, app = self._make_gui_app()

        def wait_for(pred, timeout=5):
            deadline = time.monotonic() + timeout
            while not pred() and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertTrue(pred())

        # 1. Startup check on a source ZIP keeps update_link muted as 'Updates' without opening the dialog
        zip_result = updates.UpdateResult('unknown', 'This build has no version stamp.', updates.RELEASES_URL, 'Source ZIP (no version stamp)')
        with mock.patch.object(updates, 'check', return_value=zip_result):
            app._updates(True)
            wait_for(lambda: not app.checking and app.update_result == zip_result)
        self.assertIsNone(app._updates_win)
        self.assertEqual(app.update_link.cget('text'), 'Updates')
        self.assertEqual(app.update_link.base, gui.MUTED)
        self.assertEqual(app.update_link.cget('fg'), gui.MUTED)

        # 2. Manual check opens dialog, shows checking state, disables Check now, deduplicates calls, and accents available update
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        calls = []
        avail_result = updates.UpdateResult('available', 'win-v2.10.0 is available. You have win-v2.9.0.', updates.WEB + '/releases/tag/win-v2.10.0', 'Release win-v2.9.0')

        def slow_check():
            calls.append(1)
            started.set()
            release.wait(5)
            return avail_result

        with mock.patch.object(updates, 'check', side_effect=slow_check):
            win = app._updates(False)
            self.assertTrue(started.wait(2))
            self.assertTrue(win.winfo_exists())
            ui = app._updates_ui
            self.assertIn('Checking for updates', ui['status'].cget('text'))
            self.assertFalse(ui['check_btn'].enabled)
            # Duplicate click while checking does not spawn another check
            app._updates(False)
            self.assertEqual(len(calls), 1)
            release.set()
            wait_for(lambda: not app.checking and app.update_result == avail_result)

        self.assertEqual(app.update_link.cget('text'), 'Update available')
        self.assertEqual(app.update_link.base, gui.PINK_HI)
        self.assertEqual(app.update_link.cget('fg'), gui.PINK_HI)
        app.update_link.event_generate('<Leave>')
        app.update()
        self.assertEqual(app.update_link.cget('fg'), gui.PINK_HI)
        self.assertTrue(ui['check_btn'].enabled)
        self.assertEqual(ui['build'].cget('text'), 'Release win-v2.9.0')
        self.assertIn('win-v2.10.0', ui['message'].cget('text'))
        self.assertTrue(bool(ui['open_btn'].winfo_manager()))

        # 3. Current state hides Open releases and restores muted Updates link
        cur_result = updates.UpdateResult('current', 'win-v2.10.0 is current.', '', 'Release win-v2.10.0')
        with mock.patch.object(updates, 'check', return_value=cur_result):
            app._updates(False)
            wait_for(lambda: not app.checking and app.update_result == cur_result)
        self.assertEqual(app.update_link.cget('text'), 'Updates')
        self.assertEqual(app.update_link.base, gui.MUTED)
        self.assertFalse(bool(ui['open_btn'].winfo_manager()))

        # 4. Startup checkbox inside Updates dialog persists check_updates to settings.json and is absent from doctor dialog
        ui['auto_chk'].invoke()
        app.update()
        saved = json.loads(gui.SETTINGS.read_text(encoding='utf-8'))
        self.assertTrue(saved['check_updates'])
        ui['auto_chk'].invoke()
        app.update()
        saved = json.loads(gui.SETTINGS.read_text(encoding='utf-8'))
        self.assertFalse(saved['check_updates'])

        app._open_doctor()
        def walk(widget):
            yield widget
            for child in widget.winfo_children():
                yield from walk(child)
        doctor_checks = [w for w in walk(app._doctor_win) if w.winfo_class() == 'Checkbutton']
        self.assertEqual(doctor_checks, [])
        app._doctor_win.destroy()

        # 5. Closing the Updates dialog while a check is in flight must not raise TclError
        started.clear()
        release.clear()
        with mock.patch.object(updates, 'check', side_effect=slow_check):
            app._updates(False)
            self.assertTrue(started.wait(2))
            win.destroy()
            release.set()
            wait_for(lambda: not app.checking)
            app.update()

    def test_read_profile_and_compatibility_screening(self):
        # 1. Real bundled profile parsing (TotK has build, package, shader_versions, fps_target, patches.py)
        totk_id = '0100F2C0115B6000'
        totk = library.read_profile(totk_id)
        self.assertIsNotNone(totk)
        assert totk is not None
        self.assertIn(('v720896', '1.4.3'), totk['builds'])
        self.assertEqual(totk['package'], 'v720896')
        self.assertIn('v720896', totk['shader_versions'])
        self.assertEqual(totk['fps_target'], '60')
        self.assertTrue(totk['has_patches'])
        self.assertFalse(totk['has_vk_capture'])
        self.assertFalse(totk['has_gl_capture'])

        # Multi-build profile parsing (MK8D)
        mk8d = library.read_profile('0100152000022000')
        self.assertIsNotNone(mk8d)
        assert mk8d is not None
        self.assertEqual(len(mk8d['builds']), 2)
        self.assertEqual(mk8d['shader_versions'], ['v1441792', 'v1507328'])

        # 2. Matching tested version under 4 GB -> no warnings
        base_ok = self.root / f'TotK [{totk_id}][v0].nsp'
        upd_ok = self.root / 'TotK [0100F2C0115B6800][v720896].nsp'
        base_ok.write_bytes(b'x' * 16)
        upd_ok.write_bytes(b'x' * 16)
        ok_res = library.assess_compatibility([base_ok, upd_ok], split=False)
        self.assertEqual(ok_res['warnings'], [])

        # 3. Base-only selection (no update) for TotK -> version mismatch naming 1.4.3 / v720896 and 60 fps
        base_only = self.root / f'TotK [{totk_id}].nsp'
        base_only.write_bytes(b'x' * 16)
        mm_base = library.assess_compatibility([base_only], split=False)
        self.assertEqual([w['code'] for w in mm_base['warnings']], ['version_mismatch'])
        self.assertIn('1.4.3 / v720896', mm_base['warnings'][0]['detail'])
        self.assertIn('60 fps', mm_base['warnings'][0]['detail'])

        # 4. Unregistered update [vN] tag -> version mismatch
        upd_old = self.root / 'TotK [0100F2C0115B6800][v65536].nsp'
        upd_old.write_bytes(b'x' * 16)
        mm_upd = library.assess_compatibility([base_only, upd_old], split=False)
        self.assertEqual([w['code'] for w in mm_upd['warnings']], ['version_mismatch'])
        self.assertIn('v65536', mm_upd['warnings'][0]['detail'])

        # 5. Missing [TitleID] or update lacking [vN] -> no crash and no false mismatch warnings
        untagged = self.root / 'MyGame.nsp'
        untagged.write_bytes(b'x' * 16)
        self.assertEqual(library.assess_compatibility([untagged], split=False)['warnings'], [])
        upd_untagged = self.root / 'TotK Update [0100F2C0115B6800].nsp'
        upd_untagged.write_bytes(b'x' * 16)
        self.assertEqual(library.assess_compatibility([base_only, upd_untagged], split=False)['warnings'], [])
        self.assertEqual(library.assess_compatibility([], split=False)['warnings'], [])

        # 6. Unprofiled recognized Title ID -> unprofiled warning
        unprof = self.root / 'Unknown [0100DEAD00001000][v0].nsp'
        unprof.write_bytes(b'x' * 16)
        unprof_res = library.assess_compatibility([unprof], split=False)
        self.assertEqual([w['code'] for w in unprof_res['warnings']], ['unprofiled'])
        self.assertIn('provisional profile', unprof_res['warnings'][0]['detail'])

        # 7. Shader capture profile (synthetic root with vk_capture.tsv and gl_capture.tsv)
        fake_root = self.root / 'repo'
        cap_tid = '0100CAFE00000000'
        cap_dir = fake_root / 'dm/games' / cap_tid
        cap_dir.mkdir(parents=True)
        (cap_dir / 'game.tsv').write_text(
            f'title_id\t{cap_tid}\nname\tCapture Game\nbuild\tv0\t1.0.0\tmain=abc\npackage\tv0\nshader_versions\tv0\n',
            encoding='utf-8',
        )
        (cap_dir / 'gl_capture.tsv').write_text('hash\n', encoding='utf-8')
        game_dir = self.root / 'cap_game'
        game_dir.mkdir()
        cap_nsp = game_dir / f'Capture [{cap_tid}][v0].nsp'
        cap_nsp.write_bytes(b'x' * 16)
        cap_res = library.assess_compatibility([cap_nsp], split=False, root=fake_root)
        self.assertEqual([w['code'] for w in cap_res['warnings']], ['shader_capture'])
        self.assertIn('capture IPA', cap_res['warnings'][0]['detail'])
        # Once a local capture folder exists beside the game files, the warning disappears
        (game_dir / 'gl_capture').mkdir()
        self.assertEqual(library.assess_compatibility([cap_nsp], split=False, root=fake_root)['warnings'], [])

        # 8. Oversized Single IPA (> 4 GB) threshold logic
        big_stat = os.stat_result((0o100644, 0, 0, 1, 0, 0, library.SPLIT_RECOMMEND_BYTES + 1024, 0, 0, 0))
        exact_stat = os.stat_result((0o100644, 0, 0, 1, 0, 0, library.SPLIT_RECOMMEND_BYTES, 0, 0, 0))
        orig_stat = Path.stat
        def stat_for(target_paths, result):
            def _stat(p, *a, **kw):
                return result if p in target_paths else orig_stat(p, *a, **kw)
            return _stat
        with mock.patch.object(Path, 'stat', stat_for({base_ok, upd_ok}, big_stat)):
            big_single = library.assess_compatibility([base_ok, upd_ok], split=False)
            self.assertEqual([w['code'] for w in big_single['warnings']], ['oversized_single_ipa'])
            self.assertEqual(big_single['warnings'][0]['action'], 'switch_split')
            self.assertEqual(library.assess_compatibility([base_ok, upd_ok], split=True)['warnings'], [])
        with mock.patch.object(Path, 'stat', stat_for({untagged}, exact_stat)):
            # Single file at exact 4 GB <= 4 GB -> no warning
            self.assertEqual(library.assess_compatibility([untagged], split=False)['warnings'], [])

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_compat_banner_and_one_click_split_switch(self):
        gui, app = self._make_gui_app()
        keys = self.root / 'prod.keys'
        keys.write_text('key=0\n')
        totk_base = self.root / 'TotK [0100F2C0115B6000].nsp'
        totk_upd = self.root / 'TotK [0100F2C0115B6800][v720896].nsp'
        totk_base.write_bytes(b'a')
        totk_upd.write_bytes(b'b')
        app.keys = str(keys)

        # No files -> banner hidden
        app.files = []
        app._refresh()
        self.assertFalse(app.compat_card.winfo_manager())

        # Base-only + oversized Single IPA -> banner visible above Build IPA, Build button still enabled
        big_stat = os.stat_result((0o100644, 0, 0, 1, 0, 0, 5 * 2**30, 0, 0, 0))
        orig_stat = Path.stat
        def fake_stat(p, *a, **kw):
            if p == totk_base:
                return big_stat
            return orig_stat(p, *a, **kw)

        with mock.patch.object(Path, 'stat', fake_stat):
            app.split = False
            app.files = [str(totk_base)]
            app._refresh()
            app.update()
            self.assertTrue(app.compat_card.winfo_manager())
            self.assertEqual([w['code'] for w in app.compat_warnings], ['version_mismatch', 'oversized_single_ipa'])
            self.assertEqual(app.btn.state, 'ready')

            # Find the one-click Ghost button inside compat_card and invoke it
            def find_ghosts(w):
                out = []
                for c in w.winfo_children():
                    if isinstance(c, gui.Ghost):
                        out.append(c)
                    out.extend(find_ghosts(c))
                return out

            ghosts = find_ghosts(app.compat_card.body)
            self.assertEqual(len(ghosts), 1)
            self.assertEqual(ghosts[0].text, 'Switch to App + data folder')
            ghosts[0].command()
            app.update()
            self.assertTrue(app.split)
            self.assertEqual([w['code'] for w in app.compat_warnings], ['version_mismatch'])
            self.assertTrue(app.tiles[1].selected)

            # Adding matching v720896 update clears version_mismatch too -> banner hidden
            app.files = [str(totk_base), str(totk_upd)]
            app._refresh()
            app.update()
            self.assertEqual(app.compat_warnings, [])
            self.assertFalse(app.compat_card.winfo_manager())

    def test_romfs_event_parsing_and_result_summary_formatting(self):
        spec = importlib.util.spec_from_loader('gui_helpers_test', SourceFileLoader('gui_helpers_test', str(WIN / 'gui.pyw')))
        assert spec is not None and spec.loader is not None
        gui: Any = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gui)

        self.assertIsNone(gui.parse_romfs_event({'ev': 'game', 'path': 'x'}))
        self.assertIsNone(gui.parse_romfs_event({'ev': 'romfs', 'path': ''}))
        parsed = gui.parse_romfs_event({'ev': 'romfs', 'path': r'C:\Games\0100F2C0115B6000_build\extract\v720896\RomFS.img', 'size': 17 * 2**30, 'bundle_id': 'org.nxnativewindows.0100F2C0115B6000'})
        self.assertEqual(parsed, (r'C:\Games\0100F2C0115B6000_build\extract\v720896\RomFS.img', 17 * 2**30, 'org.nxnativewindows.0100F2C0115B6000'))

        path_iml, hint_iml = gui.format_result_summary(
            r'C:\Games\TotK.ipa', split=True, iml=True,
            romfs_path=r'C:\Games\0100F2C0115B6000_build\extract\v720896\RomFS.img', romfs_size=17 * 2**30,
        )
        self.assertIn(r'C:\Games\TotK.ipa', path_iml)
        self.assertIn('RomFS.img', path_iml)
        self.assertIn('17.00 GB', path_iml)
        self.assertIn('Impactor', hint_iml)
        self.assertIn('AltStore Classic 2.2+', hint_iml)
        self.assertIn('Sideloadly strips increased-memory-limit', hint_iml)
        self.assertIn('Documents', hint_iml)
        self.assertIn('romfs.img', hint_iml)

        path_no_iml, hint_no_iml = gui.format_result_summary(
            r'C:\Games\TotK.ipa', split=True, iml=False,
            romfs_path=r'C:\Games\0100F2C0115B6000_build\extract\v720896\RomFS.mods.img', romfs_size=2 * 2**30,
        )
        self.assertIn('RomFS.mods.img', path_no_iml)
        self.assertIn('rename it to romfs.img', hint_no_iml)
        self.assertNotIn('Sideloadly strips', hint_no_iml)

        single_path, single_hint = gui.format_result_summary(r'C:\Games\Game.ipa', split=False, iml=True)
        self.assertEqual(single_path, r'C:\Games\Game.ipa')
        self.assertIn('Impactor', single_hint)
        self.assertIn('AltStore Classic 2.2+', single_hint)
        self.assertIn('Sideloadly strips it', single_hint)

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_split_romfs_event_and_open_button(self):
        gui, app = self._make_gui_app()
        ipa = self.root / 'TotK.ipa'
        ipa.write_bytes(b'ipa')
        romfs = self.root / '0100F2C0115B6000_build/extract/v720896/RomFS.img'
        romfs.parent.mkdir(parents=True)
        romfs.write_bytes(b'x' * (2 * 2**20))

        # Split build with Increased Memory Limit On
        app.current = library.selection([self.base], {'split': True, 'iml': True})
        app.started = time.time()
        app.stages, app.warn, app.cancelled = [], [], False
        app.out_ipa, app.out_romfs, app.out_romfs_size = None, None, None
        app.build_split, app.build_iml = True, True
        app._event({'ev': 'romfs', 'path': str(romfs), 'size': romfs.stat().st_size, 'bundle_id': 'org.nxnativewindows.0100F2C0115B6000'})
        app._event({'ev': 'say', 'msg': f'done: {ipa}'})
        app._done(0)
        app.update()

        res_full = getattr(app.res_path, '_full_text', app.res_path.cget('text'))
        self.assertIn(str(ipa), res_full)
        self.assertIn(str(romfs), res_full)
        self.assertIn('Impactor', app.res_hint.cget('text'))
        self.assertIn('AltStore Classic 2.2+', app.res_hint.cget('text'))
        self.assertIn('Sideloadly strips increased-memory-limit', app.res_hint.cget('text'))
        self.assertEqual(app.res_romfs_btn.winfo_manager(), 'pack')
        with mock.patch.object(app, '_reveal_in_folder') as reveal:
            app._open_romfs()
            reveal.assert_called_once_with(str(romfs))

        # Split build with Increased Memory Limit Off
        app.current = library.selection([self.base], {'split': True, 'iml': False})
        app.started = time.time()
        app.stages, app.warn, app.cancelled = [], [], False
        app.out_ipa, app.out_romfs, app.out_romfs_size = None, None, None
        app.build_split, app.build_iml = True, False
        app._event({'ev': 'romfs', 'path': str(romfs), 'size': romfs.stat().st_size, 'bundle_id': 'org.nxnativewindows.0100F2C0115B6000'})
        app._event({'ev': 'say', 'msg': f'done: {ipa}'})
        app._done(0)
        app.update()
        self.assertNotIn('Sideloadly strips', app.res_hint.cget('text'))
        self.assertIn('romfs.img', app.res_hint.cget('text'))

        # Subsequent single IPA build hides Open RomFS folder button
        app.current = library.selection([self.base], {'split': False, 'iml': True})
        app.started = time.time()
        app.stages, app.warn, app.cancelled = [], [], False
        app.out_ipa, app.out_romfs, app.out_romfs_size = None, None, None
        app.build_split, app.build_iml = False, True
        app._event({'ev': 'say', 'msg': f'done: {ipa}'})
        app._done(0)
        app.update()
        self.assertEqual(app.res_romfs_btn.winfo_manager(), '')

    def test_tutorial_uses_romfs_img_and_entitlement_safe_sideloaders(self):
        tutorial = (WIN / 'TUTORIAL.md').read_text(encoding='utf-8')
        self.assertNotIn('<GameName>-data', tutorial)
        self.assertNotIn('Import ZIP', tutorial)
        self.assertNotIn('Enable **Increased Memory Limit** in Sideloadly', tutorial)
        self.assertIn('Impactor', tutorial)
        self.assertIn('AltStore Classic', tutorial)
        self.assertIn('Documents/romfs.img', tutorial)

    def test_doctor_checks_manual_flags(self):
        import doctor
        rows = doctor.checks()
        by_name = {r['name']: r for r in rows}
        manual_expected = {'iPhoneOS SDK 26+', 'Metal compiler'}
        for name in manual_expected:
            self.assertIn(name, by_name)
            self.assertTrue(by_name[name]['required'])
            self.assertTrue(by_name[name]['manual'])
        for name, row in by_name.items():
            self.assertIsInstance(row['manual'], bool)
            if name not in manual_expected:
                self.assertFalse(row['manual'], f'{name} should not be marked manual')
        # doctor.main() must still exit 1 when only manual required items are missing
        only_manual_missing = [
            {'name': 'Python 3.12+', 'ok': True, 'detail': '3.12', 'how': '', 'required': True, 'manual': False},
            {'name': 'iPhoneOS SDK 26+', 'ok': False, 'detail': 'not found', 'how': 'extract_xip.py', 'required': True, 'manual': True},
        ]
        with mock.patch.object(doctor, 'checks', return_value=only_manual_missing), \
             mock.patch.object(sys, 'argv', ['doctor.py', '--json']), \
             mock.patch('builtins.print'):
            self.assertEqual(doctor.main(), 1)

    def test_setup_windows_exit_codes(self):
        def run_setup(post_rows, plan_cmds=(), cmd_rc=0, prepare_rc=0, has_dotnet=True):
            calls = []
            def fake_run(cmd, **kwargs):
                calls.append(cmd)
                if len(cmd) >= 3 and '--prepare-tools' in cmd:
                    return subprocess.CompletedProcess(cmd, prepare_rc)
                return subprocess.CompletedProcess(cmd, cmd_rc)
            out = []
            check_calls = [0]
            def fake_checks():
                check_calls[0] += 1
                return [] if check_calls[0] == 1 else post_rows
            with mock.patch.object(os, 'name', 'nt'), \
                 mock.patch.object(sys, 'argv', ['setup_windows.py', '--apply']), \
                 mock.patch.object(setup_windows.doctor, 'clear_caches'), \
                 mock.patch.object(setup_windows.doctor, 'checks', side_effect=fake_checks), \
                 mock.patch.object(setup_windows, 'plan', return_value=iter(plan_cmds)), \
                 mock.patch.object(setup_windows.shutil, 'which', return_value='dotnet' if has_dotnet else None), \
                 mock.patch.object(setup_windows.subprocess, 'run', side_effect=fake_run), \
                 mock.patch('builtins.print', side_effect=lambda *a, **kw: out.append(' '.join(str(x) for x in a))):
                rc = setup_windows.main()
            return rc, '\n'.join(out), calls, check_calls[0]

        # Exit 0: everything ready
        all_ok = [
            {'name': 'LLVM clang (20+)', 'ok': True, 'required': True, 'manual': False, 'how': '', 'detail': '20.1'},
            {'name': 'iPhoneOS SDK 26+', 'ok': True, 'required': True, 'manual': True, 'how': 'extract_xip', 'detail': '26.0'},
        ]
        rc, _, _, n_checks = run_setup(all_ok)
        self.assertEqual(rc, 0)
        self.assertEqual(n_checks, 2)

        # Exit 2: automated tools ready, only manual Apple downloads missing
        manual_only = [
            {'name': 'LLVM clang (20+)', 'ok': True, 'required': True, 'manual': False, 'how': '', 'detail': '20.1'},
            {'name': 'iPhoneOS SDK 26+', 'ok': False, 'required': True, 'manual': True, 'how': 'extract Xcode.xip', 'detail': 'not found'},
            {'name': 'Metal compiler', 'ok': False, 'required': True, 'manual': True, 'how': 'install Metal tools', 'detail': 'not found'},
        ]
        rc, text, _, _ = run_setup(manual_only)
        self.assertEqual(rc, 2)
        self.assertIn('extract Xcode.xip', text)
        self.assertIn('install Metal tools', text)

        # Exit 1: automated required item still missing
        auto_missing = [
            {'name': 'LLVM clang (20+)', 'ok': False, 'required': True, 'manual': False, 'how': 'install LLVM', 'detail': 'not found'},
            {'name': 'iPhoneOS SDK 26+', 'ok': False, 'required': True, 'manual': True, 'how': 'extract Xcode.xip', 'detail': 'not found'},
        ]
        rc, _, _, _ = run_setup(auto_missing)
        self.assertEqual(rc, 1)

        # Exit 1: automated install command failed even if only manual items remain
        rc, text, _, _ = run_setup(manual_only, plan_cmds=[['pip', 'install', 'lz4']], cmd_rc=1)
        self.assertEqual(rc, 1)
        self.assertIn('lz4', text)

        # Exit 1: --prepare-tools failed even if only manual items remain
        rc, text, _, _ = run_setup(manual_only, prepare_rc=1)
        self.assertEqual(rc, 1)
        self.assertIn('native .NET tools', text)

    def test_batch_launchers_python_312_and_error_handling(self):
        repo = WIN.parent
        setup_bat = (repo / 'Setup-Windows.bat').read_text(encoding='utf-8')
        gui_bat = (repo / 'Build-IPA-GUI.bat').read_text(encoding='utf-8')

        for name, content in (('Setup-Windows.bat', setup_bat), ('Build-IPA-GUI.bat', gui_bat)):
            self.assertRegex(content, r'sys\.version_info\s*>=\s*\(3,\s*12\)', f'{name} must accept Python 3.12+')
            self.assertIn('tkinter', content, f'{name} must check tkinter')
            self.assertIn('-3.14 -3.13 -3.12', content, f'{name} must probe 3.14, 3.13, and 3.12')

        # Setup-Windows.bat must check errorlevel 2 before errorlevel 1 and exit 0 on manual-only
        idx2 = setup_bat.index('if errorlevel 2 goto manual_only')
        idx1 = setup_bat.index('if errorlevel 1 goto fail', idx2)
        self.assertLess(idx2, idx1)
        manual_section = setup_bat.split(':manual_only', 1)[1].split(':no_winget', 1)[0]
        self.assertIn('pause', manual_section)
        self.assertIn('exit /b 0', manual_section)

        # Build-IPA-GUI.bat must report missing Python/tkinter, point to Setup-Windows.bat, pause, and exit 1
        self.assertIn('Setup-Windows.bat', gui_bat)
        self.assertIn('pause', gui_bat)
        self.assertIn('exit /b 1', gui_bat)

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_maintenance_exit_codes_and_manual_doctor_labels(self):
        gui, app = self._make_gui_app()
        # 1. Maintenance exit code 2 prints non-red informational message
        app.maintenance = True
        with mock.patch.object(app, '_recheck_doctor'):
            app.q.put(('maintenance', 2))
            app.update()
            time.sleep(.1)
            app.update()
        log_text = app.log.get('1.0', 'end')
        self.assertIn('Automated setup complete', log_text)
        self.assertEqual(app.log.tag_ranges('red'), ())
        self.assertTrue(app.log.tag_ranges('pink'))

        # 2. _doctor_done and _render_doctor_dialog distinguish manual Apple downloads
        results = [
            {'name': 'LLVM clang (20+)', 'ok': True, 'detail': '20.1', 'how': '', 'required': True, 'manual': False},
            {'name': 'iPhoneOS SDK 26+', 'ok': False, 'detail': 'not found', 'how': 'extract Xcode.xip', 'required': True, 'manual': True},
            {'name': 'Metal compiler (iphoneos)', 'ok': False, 'detail': 'not found', 'how': 'Metal tools', 'required': True, 'manual': True},
        ]
        app._clear_log()
        app._doctor_done(results)
        self.assertEqual(app._pill_state, ('2 Apple downloads', gui.PINK_HI))
        self.assertEqual(app.log.tag_ranges('red'), ())
        self.assertIn('Manual Apple downloads required', app.log.get('1.0', 'end'))

        app._open_doctor()
        self.addCleanup(lambda: app._doctor_win and app._doctor_win.winfo_exists() and app._doctor_win.destroy())
        def walk_texts(w):
            out = []
            try:
                t = w.cget('text')
                if t: out.append(str(t))
            except Exception:
                pass
            for ch in w.winfo_children():
                out.extend(walk_texts(ch))
            return out
        dialog_text = '\n'.join(walk_texts(app._doctor_list))
        self.assertIn('Required — manual Apple download', dialog_text)
        self.assertNotIn('Required — missing', dialog_text)

    def test_gui_startup_crash_dialog_and_logging(self):
        spec = importlib.util.spec_from_loader('gui_crash_test', SourceFileLoader('gui_crash_test', str(WIN / 'gui.pyw')))
        assert spec is not None and spec.loader is not None
        gui: Any = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gui)
        gui.STATE = self.root

        # With ctypes.windll present: logs traceback and invokes MessageBoxW
        fake_windll = mock.Mock()
        import ctypes
        with mock.patch.object(gui, 'App', side_effect=RuntimeError('startup boom')), \
             mock.patch.object(ctypes, 'windll', fake_windll, create=True), \
             mock.patch.object(sys, 'stderr', None):
            rc = gui.main()
        self.assertEqual(rc, 1)
        crash_log = self.root / 'gui_crash.log'
        self.assertTrue(crash_log.is_file())
        self.assertIn('startup boom', crash_log.read_text(encoding='utf-8'))
        fake_windll.user32.MessageBoxW.assert_called_once()
        args = fake_windll.user32.MessageBoxW.call_args[0]
        self.assertIn('startup boom', args[1])

        # Without ctypes.windll (non-Windows): does not crash while reporting
        with mock.patch.object(gui, 'App', side_effect=RuntimeError('linux boom')), \
             mock.patch.object(ctypes, 'windll', None, create=True), \
             mock.patch.object(sys, 'stderr', None):
            rc = gui.main()
        self.assertEqual(rc, 1)
        self.assertIn('linux boom', crash_log.read_text(encoding='utf-8'))

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_font_scaling_reflow_and_browse_scroll(self):
        gui, app = self._make_gui_app()
        app.deiconify()
        app.update()

        # Verify pill resizes dynamically for longer status strings
        app._pill('OK', gui.OK)
        w_short = int(float(app.pill['width']))
        app._pill('12 required tools missing', gui.BAD)
        w_long = int(float(app.pill['width']))
        self.assertGreater(w_long, w_short)

        # Verify drop canvas wraps and grows at narrow width without resize loops
        app._draw_drop()
        h_wide = int(float(app.drop['height']))
        app.geometry('640x520')
        app.update()
        app._draw_drop()
        h_narrow = int(float(app.drop['height']))
        self.assertGreaterEqual(h_narrow, h_wide)

        # Verify _browse computes rowheight from font metrics and has a scrollable detail pane
        self.base.write_bytes(b'game')
        game = app.library.remember(library.selection([self.base], {}))
        game['name'] = 'A Very Long Nintendo Switch Game Title That Must Wrap Cleanly Inside The Detail Pane'
        app.library.save()
        app._browse('Library')
        app.update()
        row_h = int(gui.ttk.Style(app).lookup('Games.Treeview', 'rowheight'))
        self.assertGreaterEqual(row_h, 39)
        scrollbars = []
        def walk(w):
            for c in w.winfo_children():
                if isinstance(c, gui.ttk.Scrollbar):
                    scrollbars.append(c)
                walk(c)
        walk(app.browser)
        # One scrollbar for the Treeview table and one for the scrollable detail pane
        self.assertGreaterEqual(len(scrollbars), 2)
        app.browser.destroy()

    def test_library_queue_edits_and_persistence(self):
        games = []
        for i in range(4):
            p = self.root / f'Game{i}.nup'
            p.touch()
            g = self.lib.remember(library.selection([p], {}))
            self.lib.enqueue(g)
            games.append(g)
        ids = [g['id'] for g in games]

        # Active item cannot be removed or moved; waiting item cannot move into index 0
        with self.assertRaises(ValueError):
            self.lib.remove_queued(ids[0], active_id=ids[0])
        with self.assertRaises(ValueError):
            self.lib.move_queued(ids[0], 1, active_id=ids[0])
        with self.assertRaises(ValueError):
            self.lib.move_queued(ids[1], -1, active_id=ids[0])

        # Reorder waiting items while active item runs and verify atomic reload
        self.assertTrue(self.lib.move_queued(ids[3], -1, active_id=ids[0]))
        self.assertEqual([g['id'] for g in library.Library(self.path).queue], [ids[0], ids[1], ids[3], ids[2]])
        self.assertTrue(self.lib.move_queued(ids[1], 1, active_id=ids[0]))
        self.assertEqual([g['id'] for g in library.Library(self.path).queue], [ids[0], ids[3], ids[1], ids[2]])
        self.assertFalse(self.lib.move_queued(ids[2], 1, active_id=ids[0]))

        # Remove a waiting item while active item runs and verify atomic reload
        self.assertTrue(self.lib.remove_queued(ids[1], active_id=ids[0]))
        self.assertEqual([g['id'] for g in library.Library(self.path).queue], [ids[0], ids[3], ids[2]])
        self.assertFalse(self.lib.remove_queued('missing-id', active_id=ids[0]))

        # Clear waiting items while keeping active item
        self.assertEqual(self.lib.clear_queue(active_id=ids[0]), 2)
        self.assertEqual([g['id'] for g in library.Library(self.path).queue], [ids[0]])
        self.assertEqual(self.lib.clear_queue(active_id=ids[0]), 0)

        # finish() preserves queue[0] when remove_from_queue=False and pops when True
        self.lib.finish(self.lib.queue[0], 'Cancelled', 1.5, [], queued=True, remove_from_queue=False)
        self.assertEqual([g['id'] for g in library.Library(self.path).queue], [ids[0]])
        self.lib.finish(self.lib.queue[0], 'Cancelled', 1.5, [], queued=True, remove_from_queue=True)
        self.assertEqual(library.Library(self.path).queue, [])

        # Idle reorder and clear_queue(active_id=None)
        for g in games[:2]:
            self.lib.enqueue(g)
        self.assertFalse(self.lib.move_queued(ids[0], -1))
        self.assertTrue(self.lib.move_queued(ids[1], -1))
        self.assertEqual([g['id'] for g in library.Library(self.path).queue], [ids[1], ids[0]])
        self.assertEqual(self.lib.clear_queue(), 2)
        self.assertEqual(library.Library(self.path).queue, [])

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_queue_edits_while_running_and_clear_queue(self):
        gui, app = self._make_gui_app()
        jobs = []
        for i in range(4):
            p = self.root / f'QueueEdit{i}.nup'
            p.touch()
            app._new_game()
            app.files = [str(p)]
            app._remember(True)
            jobs.append(app.library.queue[-1])
        ids = [j['id'] for j in jobs]

        release = threading.Event()
        self.addCleanup(release.set)
        started = threading.Event()

        def fake_popen(*args, **kwargs):
            started.set()
            proc = mock.Mock()
            proc.stdout = [json.dumps(dict(ev='say', msg='done: game.ipa'))]
            proc.wait.side_effect = lambda: (release.wait(10), 0)[1]
            return proc

        with mock.patch.object(gui.subprocess, 'Popen', side_effect=fake_popen):
            app.running_queue = True
            app._next()
            self.assertTrue(started.wait(2))
            app.update()

            app._browse('Queue')
            win = app.browser
            footer = win.footer
            buttons = {b.cget('text'): b for b in footer.winfo_children() if b.winfo_class() == 'Button'}
            self.assertTrue({'Move up', 'Move down', 'Remove from queue', 'Clear Queue'}.issubset(buttons))
            body = next(w for w in win.winfo_children() if any(c.winfo_class() == 'Treeview' for c in w.winfo_children()))
            table = next(c for c in body.winfo_children() if c.winfo_class() == 'Treeview')

            # Attempting to remove or move the running item at index 0 is blocked; moving index 1 ahead of 0 warns
            table.selection_set('0')
            win.sync_state()
            self.assertEqual(buttons['Remove from queue'].cget('state'), 'disabled')
            self.assertEqual(buttons['Move down'].cget('state'), 'disabled')
            with mock.patch.object(gui.messagebox, 'showwarning') as warn:
                table.selection_set('1')
                win.sync_state()
                buttons['Move up'].invoke()
                self.assertEqual(warn.call_count, 1)
            self.assertEqual([g['id'] for g in app.library.queue], ids)

            # Reorder and remove waiting items while active build runs
            table.selection_set('3')
            win.sync_state()
            buttons['Move up'].invoke()
            self.assertEqual([g['id'] for g in app.library.queue], [ids[0], ids[1], ids[3], ids[2]])
            self.assertEqual([g['id'] for g in library.Library(app.library.path).queue], [ids[0], ids[1], ids[3], ids[2]])

            table.selection_set('1')
            win.sync_state()
            buttons['Move down'].invoke()
            self.assertEqual([g['id'] for g in app.library.queue], [ids[0], ids[3], ids[1], ids[2]])

            table.selection_set('2')
            win.sync_state()
            buttons['Remove from queue'].invoke()
            self.assertEqual([g['id'] for g in app.library.queue], [ids[0], ids[3], ids[2]])
            self.assertEqual(app.queue_link.cget('text'), 'Queue  3')

            # Clear Queue removes only waiting items (index >= 1) while active build continues
            buttons['Clear Queue'].invoke()
            self.assertEqual([g['id'] for g in app.library.queue], [ids[0]])
            self.assertEqual([g['id'] for g in library.Library(app.library.path).queue], [ids[0]])
            self.assertEqual(app.queue_link.cget('text'), 'Queue  1')

            # Active build finishes normally and _next() exits cleanly on empty queue
            release.set()
            deadline = time.monotonic() + 5
            while (app.running_queue or app.library.queue) and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertFalse(app.running_queue)
            self.assertEqual(app.library.queue, [])
            self.assertEqual(app.library.history[0]['status'], 'Ready')
            win.destroy()

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_split_cancel_current_vs_stop_queue(self):
        gui, app = self._make_gui_app()

        # Single build shows only "Cancel"
        single = self.root / 'Single.nup'
        single.touch()
        release_single = threading.Event()
        self.addCleanup(release_single.set)
        def fake_single(*args, **kwargs):
            proc = mock.Mock()
            proc.stdout = [json.dumps(dict(ev='say', msg='done: single.ipa'))]
            proc.wait.side_effect = lambda: (release_single.wait(10), 0)[1]
            return proc
        with mock.patch.object(gui.subprocess, 'Popen', side_effect=fake_single):
            app.files = [str(single)]
            self.assertTrue(app._start())
            self.assertEqual(app.cancel.cget('text'), 'Cancel')
            self.assertEqual(app.cancel.winfo_manager(), 'pack')
            self.assertEqual(app.stop_queue_btn.winfo_manager(), '')
            release_single.set()
            deadline = time.monotonic() + 5
            while app.proc is not None and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)

        # Queued build shows "Cancel current" and "Stop queue"
        jobs = []
        for i in range(3):
            p = self.root / f'Split{i}.nup'
            p.touch()
            app._new_game()
            app.files = [str(p)]
            app._remember(True)
            jobs.append(app.library.queue[-1])
        ids = [j['id'] for j in jobs]

        gates = [threading.Event(), threading.Event()]
        for g in gates:
            self.addCleanup(g.set)
        started_ids = []

        def fake_queued(*args, **kwargs):
            idx = len(started_ids)
            started_ids.append(app.library.queue[0]['id'])
            proc = mock.Mock()
            proc.poll.return_value = None
            proc.stdout = [json.dumps(dict(ev='stage_end', name='Compile', elapsed=1, ok=False))]
            gate = gates[idx] if idx < len(gates) else None
            proc.wait.side_effect = (lambda g=gate: (g.wait(10), 1)[1]) if gate else (lambda: 1)
            return proc

        with mock.patch.object(gui.subprocess, 'Popen', side_effect=fake_queued), \
             mock.patch.object(gui.subprocess, 'run'), \
             mock.patch.object(os, 'getpgid', create=True), \
             mock.patch.object(os, 'killpg', create=True):
            app.running_queue = True
            app._next()
            deadline = time.monotonic() + 5
            while len(started_ids) < 1 and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertEqual(app.cancel.cget('text'), 'Cancel current')
            self.assertEqual(app.cancel.winfo_manager(), 'pack')
            self.assertEqual(app.stop_queue_btn.winfo_manager(), 'pack')

            # Cancel current pops queue[0] and advances to queue[1]
            app._cancel(stop_queue=False)
            self.assertTrue(app.running_queue)
            gates[0].set()
            while len(started_ids) < 2 and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertEqual(started_ids, [ids[0], ids[1]])
            self.assertEqual(app.library.history[0]['status'], 'Cancelled')
            self.assertEqual([g['id'] for g in app.library.queue], [ids[1], ids[2]])

            # Stop queue halts the queue and preserves queue[0] (ids[1]) on disk
            app._cancel(stop_queue=True)
            self.assertFalse(app.running_queue)
            gates[1].set()
            while app.proc is not None and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertFalse(app.running_queue)
            self.assertEqual(app.library.history[0]['status'], 'Cancelled')
            self.assertEqual([g['id'] for g in app.library.queue], [ids[1], ids[2]])
            self.assertEqual([g['id'] for g in library.Library(app.library.path).queue], [ids[1], ids[2]])
            self.assertEqual(app.cancel.winfo_manager(), '')
            self.assertEqual(app.stop_queue_btn.winfo_manager(), '')

    def test_discover_depth_limit_grouping_and_nup(self):
        games_root = self.root / 'SwitchGames'
        # Depth 0: flat multi-game files (Game A base + update + real Switch DLC base+0x1000+1)
        games_root.mkdir()
        a_base = games_root / 'Alpha [0100100000002000] [v0].nsp'
        a_upd = games_root / 'Alpha [0100100000002800] [v65536].nsp'
        a_dlc = games_root / 'Alpha DLC [0100100000003001].nsp'
        # Depth 1: Game B base + same-prefix DLC
        d1 = games_root / 'Beta'
        d1.mkdir()
        b_base = d1 / 'Beta [0100200000004000].xci'
        b_dlc = d1 / 'Beta Pack [0100200000004001].nsp'
        # Depth 2: independent .nup files
        d2 = d1 / 'Sub2'
        d2.mkdir()
        nup1 = d2 / 'IndieOne.nup'
        nup2 = d2 / 'IndieTwo.nup'
        # Depth 3: Game C (included at max_depth=3)
        d3 = d2 / 'Sub3'
        d3.mkdir()
        c_base = d3 / 'Gamma [0100300000006000].nsz'
        # Depth 4: Game D (excluded because depth > 3)
        d4 = d3 / 'Sub4'
        d4.mkdir()
        d_base = d4 / 'TooDeep [0100400000008000].xcz'
        # Untagged & duplicate filename conflict
        untagged = games_root / 'UntaggedGame.nsp'
        dup_copy = d1 / a_base.name

        for f in (a_base, a_upd, a_dlc, b_base, b_dlc, nup1, nup2, c_base, d_base, untagged, dup_copy):
            f.write_bytes(b'x')

        res = library.discover([games_root, games_root])
        self.assertFalse(res['cancelled'])
        by_tid = {g['title_id']: g for g in res['games'] if g['title_id']}
        self.assertEqual(set(by_tid.keys()), {'0100100000002000', '0100200000004000', '0100300000006000'})
        self.assertEqual(len(by_tid['0100100000002000']['files']), 3)
        self.assertEqual(by_tid['0100100000002000']['version'], 'v65536')
        self.assertEqual(len(by_tid['0100200000004000']['files']), 2)
        self.assertEqual(by_tid['0100300000006000']['files'], [str(c_base)])
        nup_games = [g for g in res['games'] if g['files'][0].endswith('.nup')]
        self.assertEqual(len(nup_games), 2)
        self.assertTrue(all(len(g['files']) == 1 for g in nup_games))
        # Every discovered game satisfies selection() invariants
        for g in res['games']:
            library.selection(g['files'], {})
        reasons = {Path(s['path']).name: s['reason'] for s in res['skipped']}
        self.assertEqual(reasons.get('UntaggedGame.nsp'), 'untagged')
        self.assertEqual(reasons.get(a_base.name), 'conflict')

    def test_discover_skips_staging_build_hidden_mods_and_symlink_loops(self):
        scan_root = self.root / 'LibraryRoot'
        scan_root.mkdir()
        real_game = scan_root / 'Real [010050000000A000].nsp'
        real_game.write_bytes(b'real')

        for skip_dir in ('010050000000A000_abcdef123456_nxw', '010050000000A000_build', '.hidden', 'mods'):
            d = scan_root / skip_dir
            d.mkdir()
            (d / 'Skipped [010060000000C000].nsp').write_bytes(b'skip')

        sub = scan_root / 'sub'
        sub.mkdir()
        loop = sub / 'loop'
        try:
            loop.symlink_to(scan_root, target_is_directory=True)
        except OSError:
            pass  # Windows without symlink privilege

        res = library.discover([scan_root])
        self.assertFalse(res['cancelled'])
        tids = [g['title_id'] for g in res['games']]
        self.assertEqual(tids, ['010050000000A000'])

    def test_discover_cancellation(self):
        scan_root = self.root / 'CancelRoot'
        (scan_root / 'a').mkdir(parents=True)
        (scan_root / 'a' / 'One [010070000000E000].nsp').write_bytes(b'1')
        (scan_root / 'b').mkdir(parents=True)
        (scan_root / 'b' / 'Two [010080000000E000].nsp').write_bytes(b'2')

        checks = 0
        def cancel_soon():
            nonlocal checks
            checks += 1
            return checks >= 3

        res = library.discover([scan_root], is_cancelled=cancel_soon)
        self.assertTrue(res['cancelled'])
        self.assertEqual(res['games'], [])

    def test_reconcile_preserves_metadata_and_missing_entries(self):
        folder = self.root / 'Watched'
        folder.mkdir()
        base = folder / 'Hero [0100900000002000].nsp'
        base.write_bytes(b'base')

        first = library.discover([folder])
        summary1 = self.lib.reconcile(first['games'], roots=[folder])
        self.assertEqual(summary1, dict(total=1, added=1, updated=0, unchanged=0))

        # Customize options, cover, and build history on the discovered entry
        gid1 = next(iter(self.lib.games))
        entry = self.lib.games[gid1]
        entry['options']['lang'] = 'ja'
        entry['options']['split'] = True
        entry['cover'] = str(folder / 'cover.png')
        entry['build'] = str(folder / '0100900000002000_build')
        self.lib.finish(entry, 'Ready', 42, [], str(folder / 'hero.ipa'))
        self.lib.enqueue(entry)

        # Add an update NSP to the watched folder -> reconcile updates in-place & preserves metadata
        upd = folder / 'Hero [0100900000002800] [v65536].nsp'
        upd.write_bytes(b'upd')
        second = library.discover([folder])
        summary2 = self.lib.reconcile(second['games'], roots=[folder])
        self.assertEqual(summary2, dict(total=1, added=0, updated=1, unchanged=0))
        self.assertEqual(len(self.lib.games), 1)
        updated_entry = next(iter(self.lib.games.values()))
        self.assertEqual(updated_entry['version'], 'v65536')
        self.assertEqual(updated_entry['options']['lang'], 'ja')
        self.assertTrue(updated_entry['options']['split'])
        self.assertEqual(updated_entry['cover'], str(folder / 'cover.png'))
        self.assertEqual(updated_entry['status'], 'Ready')
        self.assertEqual(len(self.lib.history), 1)
        self.assertEqual(len(self.lib.queue), 1)

        # Removing files from disk never deletes the library entry, history, or queue
        base.unlink()
        upd.unlink()
        third = library.discover([folder])
        summary3 = self.lib.reconcile(third['games'], roots=[folder])
        self.assertEqual(summary3, dict(total=0, added=0, updated=0, unchanged=0))
        self.assertEqual(len(self.lib.games), 1)
        self.assertEqual(len(self.lib.history), 1)
        self.assertEqual(len(self.lib.queue), 1)

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_watched_folders_startup_rescan_and_cancellation(self):
        watched = self.root / 'WatchedGames'
        watched.mkdir()
        g1 = watched / 'First [0100A00000002000].nsp'
        g1.write_bytes(b'1')

        # 1. Empty Library view shows Scan folders & Rescan controls and updated empty state
        gui, app = self._make_gui_app()
        app._browse('Library')
        win = app.browser
        self.assertTrue(hasattr(win, 'scan_folders_btn'))
        self.assertTrue(hasattr(win, 'rescan_btn'))
        self.assertIn('No scan folders configured', win.scan_status_lbl.cget('text'))
        win.destroy()

        # 2. Adding a watched folder persists to settings.json and scans on a background thread
        main_tid = threading.get_ident()
        scan_threads = []
        orig_discover = library.discover
        def tracking_discover(*a, **kw):
            scan_threads.append(threading.get_ident())
            return orig_discover(*a, **kw)

        with mock.patch.object(gui.library, 'discover', side_effect=tracking_discover):
            app._add_scan_folder(str(watched), rescan=True)
            deadline = time.monotonic() + 5
            while (app._scanning or len(app.library.games) < 1) and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
        self.assertTrue(scan_threads and scan_threads[0] != main_tid)
        self.assertEqual(len(app.library.games), 1)
        saved_settings = json.loads(gui.SETTINGS.read_text(encoding='utf-8'))
        self.assertEqual(saved_settings['scan_folders'], [str(watched)])

        # Customize saved option and add an update file before simulating restart
        gid = next(iter(app.library.games))
        app.library.games[gid]['options']['lang'] = 'fr'
        app.library.save()
        (watched / 'First [0100A00000002800] [v131072].nsp').write_bytes(b'upd')
        app.destroy()

        # 3. Restarting the app automatically scans watched folders and preserves saved options
        app2 = gui.App()
        self.addCleanup(lambda: app2.winfo_exists() and app2.destroy())
        app2.withdraw()
        deadline = time.monotonic() + 5
        while (not app2._scan_status or app2._scanning) and time.monotonic() < deadline:
            app2.update()
            time.sleep(.01)
        self.assertEqual(len(app2.library.games), 1)
        reloaded = next(iter(app2.library.games.values()))
        self.assertEqual(reloaded['version'], 'v131072')
        self.assertEqual(reloaded['options']['lang'], 'fr')

        # 4. Overlapping Rescan cancels stale scan generation and applies only the latest
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        calls = []
        def gated_discover(dirs, prefs=None, is_cancelled=None, **kw):
            idx = len(calls)
            calls.append(idx)
            if idx == 0:
                started.set()
                release.wait(5)
                if is_cancelled and is_cancelled():
                    return dict(games=[], skipped=[], cancelled=True)
                return dict(games=[library.selection([self.root / 'Stale.nup'], {})], skipped=[], cancelled=False)
            return orig_discover(dirs, prefs=prefs, is_cancelled=is_cancelled)

        (self.root / 'Stale.nup').write_bytes(b's')
        with mock.patch.object(gui.library, 'discover', side_effect=gated_discover):
            app2._start_library_scan()
            self.assertTrue(started.wait(2))
            app2._start_library_scan()
            release.set()
            deadline = time.monotonic() + 5
            while (app2._scanning or len(calls) < 2) and time.monotonic() < deadline:
                app2.update()
                time.sleep(.01)
            app2.update()
        self.assertEqual(len(app2.library.games), 1)
        self.assertFalse(any(g['files'][0].endswith('Stale.nup') for g in app2.library.games.values()))

        # 5. Removing a watched folder persists to settings.json without deleting library entries
        app2._remove_scan_folder(str(watched))
        self.assertEqual(app2.scan_folders, [])
        self.assertEqual(len(app2.library.games), 1)

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_multi_game_folder_pick_and_drop_prompts_watched_import(self):
        multi = self.root / 'MultiGames'
        (multi / 'GameOne').mkdir(parents=True)
        (multi / 'GameOne' / 'One [0100B00000002000].nsp').write_bytes(b'1')
        (multi / 'GameTwo').mkdir(parents=True)
        (multi / 'GameTwo' / 'Two [0100C00000004000].nsp').write_bytes(b'2')

        gui, app = self._make_gui_app()
        with mock.patch.object(gui.messagebox, 'askyesno', return_value=True) as askyesno:
            app._on_drop([str(multi)])
            deadline = time.monotonic() + 5
            while (not app.browser or len(app.library.games) < 2) and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
        askyesno.assert_called_once()
        self.assertIn(str(multi), app.scan_folders)
        self.assertEqual(len(app.library.games), 2)
        self.assertTrue(app.browser and app.browser.winfo_exists())

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_custom_widgets_disabled_state_and_click_blocking(self):
        gui, app = self._make_gui_app()
        clicks = []
        link = gui.Link(app, 'Test link', lambda: clicks.append('link'))
        ghost = gui.Ghost(app, 'Test ghost', lambda: clicks.append('ghost'))
        choice = gui.Choice(app, 'Title', 'Subtitle', lambda: clicks.append('choice'))
        app.update_idletasks()

        # Enabled by default
        for w in (link, ghost, choice):
            self.assertTrue(w.enabled)
            self.assertEqual(w.cget('cursor'), 'hand2')

        # Disable all three: cursor becomes arrow, clicks & hovers ignored
        link.set_enabled(False)
        ghost.set_enabled(False)
        choice.set_enabled(False)

        self.assertEqual(link.cget('cursor'), 'arrow')
        self.assertEqual(link.cget('fg'), gui.DISABLED_FG)
        self.assertEqual(ghost.cget('cursor'), 'arrow')
        self.assertEqual(choice.cget('cursor'), 'arrow')
        self.assertEqual(choice._title_lbl.cget('cursor'), 'arrow')
        self.assertEqual(choice._title_lbl.cget('fg'), gui.DISABLED_FG)

        link._on_enter()
        self.assertEqual(link.cget('fg'), gui.DISABLED_FG)
        link._on_click()
        ghost.event_generate('<ButtonRelease-1>')
        choice._title_lbl.event_generate('<Button-1>')
        app.update()
        self.assertEqual(clicks, [])

        # Re-enable: cursor returns to hand2 and clicks work again
        link.set_enabled(True)
        ghost.set_enabled(True)
        choice.set_enabled(True)
        self.assertEqual(link.cget('cursor'), 'hand2')
        self.assertEqual(ghost.cget('cursor'), 'hand2')
        self.assertEqual(choice.cget('cursor'), 'hand2')
        link._on_click()
        self.assertEqual(clicks, ['link'])

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_busy_state_disables_controls_dialogs_and_guards_handlers(self):
        gui, app = self._make_gui_app()
        self.base.write_bytes(b'game')
        keys = self.root / 'prod.keys'
        keys.write_text('key=0\n')

        # View catalog is disabled when self.files is empty
        self.assertFalse(app.catalog_link.enabled)
        self.assertEqual(app.catalog_link.cget('cursor'), 'arrow')

        # Adding a game file enables View catalog
        app.files = [str(self.base)]
        app.keys = str(keys)
        app.out = str(self.root / 'saved.ipa')
        app._refresh()
        self.assertTrue(app.catalog_link.enabled)
        self.assertEqual(app.catalog_link.cget('cursor'), 'hand2')
        self.assertEqual(app.lock_lbl.cget('text'), '')

        # Populate library, queue, and history for browser dialog checks
        game = app.library.remember(library.selection([self.base], {'out': app.out}))
        app.library.enqueue(game)
        app.library.finish(game, 'Ready', 12, [], ipa=app.out, queued=False)

        # Open Toolchain dialog and Library dialog
        app._open_doctor()
        app._browse('Library')
        self.assertTrue(app._doctor_xip_btn.enabled)
        self.assertEqual(app.browser.action_buttons['load'].cget('state'), 'normal')

        # Enter busy state (maintenance)
        app.maintenance = True
        app._sync_controls()

        self.assertTrue(app._is_busy())
        self.assertIn('locked', app.lock_lbl.cget('text').lower())
        for w in (app.add_files_link, app.add_folder_link, app.new_game_link,
                  app.save_lib_link, app.add_queue_link, app.keys_btn,
                  app.out_link, app.out_reset, *app.tiles, *app.iml_tiles, *app._adv_links):
            self.assertFalse(w.enabled)
            self.assertEqual(w.cget('cursor'), 'arrow')
        for e in app._adv_entries:
            self.assertEqual(e.cget('state'), 'disabled')
        for cb in app._adv_combos:
            self.assertEqual(str(cb.cget('state')), 'disabled')
        for ck in app._adv_checks:
            self.assertEqual(ck.cget('state'), 'disabled')
        self.assertEqual(app.drop.cget('cursor'), 'arrow')
        self.assertTrue(app._remove_btns)
        self.assertEqual(app._remove_btns[0].cget('cursor'), 'arrow')
        # Non-mutating controls stay enabled
        self.assertTrue(app.cancel.enabled)
        self.assertTrue(app.det_link.enabled)
        self.assertTrue(app.adv_link.enabled)
        # Toolchain dialog buttons disabled
        self.assertFalse(app._doctor_xip_btn.enabled)
        self.assertEqual(app._doctor_xip_btn.cget('cursor'), 'arrow')
        # Library dialog: Load in builder disabled, Show IPA stays enabled
        self.assertEqual(app.browser.action_buttons['load'].cget('state'), 'disabled')
        self.assertEqual(app.browser.action_buttons['load'].cget('cursor'), 'arrow')
        self.assertEqual(app.browser.action_buttons['ipa'].cget('state'), 'normal')

        # Output path handlers are blocked while busy
        with mock.patch.object(gui.filedialog, 'asksaveasfilename') as asksave:
            app._pick_out()
            app._reset_out()
            asksave.assert_not_called()
            self.assertEqual(app.out, str(self.root / 'saved.ipa'))

        # _extract_xip is blocked during maintenance and running_queue before file dialog or log write
        log_before = app.log.get('1.0', 'end')
        with mock.patch.object(gui.filedialog, 'askopenfilename') as askopen:
            app._extract_xip()
            askopen.assert_not_called()
        self.assertEqual(app.log.get('1.0', 'end'), log_before)

        # Switch to Queue tab while running_queue=True: Pause after current enabled, Remove disabled
        app.maintenance = False
        app.running_queue = True
        app._browse('Queue')
        self.assertEqual(app.browser.action_buttons['run'].cget('text'), 'Pause after current')
        self.assertEqual(app.browser.action_buttons['run'].cget('state'), 'normal')
        self.assertEqual(app.browser.action_buttons['remove'].cget('state'), 'disabled')
        with mock.patch.object(gui.filedialog, 'askopenfilename') as askopen:
            app._extract_xip()
            askopen.assert_not_called()
        self.assertEqual(app.log.get('1.0', 'end'), log_before)

        # History tab keeps Show IPA and Show logs enabled while busy
        app._browse('History')
        self.assertEqual(app.browser.action_buttons['load'].cget('state'), 'disabled')
        self.assertEqual(app.browser.action_buttons['ipa'].cget('state'), 'normal')
        self.assertEqual(app.browser.action_buttons['logs'].cget('state'), 'normal')

        # Returning to idle automatically re-enables main controls, Queue buttons, and Doctor buttons
        app._browse('Queue')
        app.running_queue = False
        app._sync_controls()
        self.assertFalse(app._is_busy())
        self.assertEqual(app.lock_lbl.cget('text'), '')
        self.assertTrue(app.out_link.enabled)
        self.assertTrue(app._doctor_xip_btn.enabled)
        self.assertEqual(app.browser.action_buttons['run'].cget('text'), 'Run queue')
        self.assertEqual(app.browser.action_buttons['run'].cget('state'), 'normal')
        self.assertEqual(app.browser.action_buttons['remove'].cget('state'), 'normal')

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_restores_out_on_startup_and_preserves_global_defaults(self):
        # Verify library defaults split and backward compatibility
        self.assertEqual(library.DEFAULTS, {**library.GAME_DEFAULTS, **library.GLOBAL_DEFAULTS})
        self.assertIn('out', library.GLOBAL_DEFAULTS)
        self.assertIn('app_name', library.GAME_DEFAULTS)

        spec = importlib.util.spec_from_loader('gui_test_prefs', SourceFileLoader('gui_test_prefs', str(WIN / 'gui.pyw')))
        assert spec is not None and spec.loader is not None
        gui: Any = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gui)
        gui.STATE, gui.SETTINGS = self.root, self.root / 'settings.json'
        saved_out = str(self.root / 'custom_out.ipa')
        library.save(gui.SETTINGS, {
            'check_updates': False,
            'out': saved_out,
            'split': True,
            'iml': False,
            'lang': 'ja',
            'pso_ios_min': '26.0',
            'show_fps': False,
            'achievements': False,
            'mods_enabled': False,
        })
        gui.App._doctor = lambda app: None
        gui.enable_file_drop = lambda *a: None
        app = gui.App()
        self.addCleanup(lambda: app.winfo_exists() and app.destroy())
        app.withdraw()

        # Startup restores saved out path and global prefs
        self.assertEqual(app.out, saved_out)
        self.assertTrue(app.split)
        self.assertFalse(app.iml)
        self.assertEqual(app.lang_var.get(), 'ja')
        self.assertEqual(app.pso_min_var.get(), '26.0')
        self.assertFalse(app.show_fps_var.get())
        self.assertFalse(app.achievements_var.get())
        self.assertFalse(app.mods_enabled_var.get())

        # Set per-game overrides, then switch to a new folder via _add_folder
        folder_a = self.root / 'folder_a'
        folder_b = self.root / 'folder_b'
        folder_a.mkdir(); folder_b.mkdir()
        game_a = folder_a / 'GameA [0100000000001000].nsp'
        game_b = folder_b / 'GameB [0100000000002000].nsp'
        game_a.write_bytes(b'a'); game_b.write_bytes(b'b')
        app.files = [str(game_a)]
        app.app_name_var.set('Custom Game A')
        app.bundle_id_var.set('org.example.gamea')
        app.icon_var.set('/tmp/icon.png')
        app.mods_var.set('/tmp/mods')

        with mock.patch.object(gui.filedialog, 'askdirectory', return_value=str(folder_b)):
            app._add_folder()
            deadline = time.monotonic() + 3
            while app.files != [str(game_b)] and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)

        # Per-game fields cleared, global preferences preserved from self.s
        self.assertEqual(app.files, [str(game_b)])
        self.assertEqual(app.app_name_var.get(), '')
        self.assertEqual(app.bundle_id_var.get(), '')
        self.assertEqual(app.icon_var.get(), '')
        self.assertEqual(app.mods_var.get(), '')
        self.assertEqual(app.out, saved_out)
        self.assertTrue(app.split)
        self.assertFalse(app.iml)
        self.assertEqual(app.lang_var.get(), 'ja')
        self.assertEqual(app.pso_min_var.get(), '26.0')
        self.assertFalse(app.show_fps_var.get())
        self.assertFalse(app.achievements_var.get())
        self.assertFalse(app.mods_enabled_var.get())

        # Removing the last file also clears per-game fields while preserving global preferences
        app.app_name_var.set('Custom Game B')
        app.bundle_id_var.set('org.example.gameb')
        app._remove(0)
        self.assertEqual(app.files, [])
        self.assertEqual(app.app_name_var.get(), '')
        self.assertEqual(app.bundle_id_var.get(), '')
        self.assertEqual(app.out, saved_out)
        self.assertTrue(app.split)
        self.assertFalse(app.iml)
        self.assertEqual(app.lang_var.get(), 'ja')
        self.assertFalse(app.show_fps_var.get())
        self.assertFalse(app.achievements_var.get())
        self.assertFalse(app.mods_enabled_var.get())

        # _new_game also clears per-game fields while preserving global preferences
        app.files = [str(game_a)]
        app.app_name_var.set('Again')
        app._new_game()
        self.assertEqual(app.files, [])
        self.assertEqual(app.app_name_var.get(), '')
        self.assertEqual(app.out, saved_out)
        self.assertTrue(app.split)
        self.assertFalse(app.iml)
        self.assertEqual(app.lang_var.get(), 'ja')

    def test_dump_and_build_folder_detection_selection_staging_and_cache(self):
        # Extracted dump folders (base/exefs, flat exefs/main.npdm, updates-only) and existing build folder
        dump_base = self.root / 'Switch2Dump'
        (dump_base / 'base/exefs').mkdir(parents=True)
        dump_flat = self.root / 'FlatDump'
        (dump_flat / 'exefs').mkdir(parents=True)
        (dump_flat / 'exefs/main.npdm').write_bytes(b'META')
        dump_upd = self.root / 'UpdateOnlyDump'
        (dump_upd / 'updates/65536/exefs').mkdir(parents=True)
        (dump_upd / 'updates/65536/exefs/main.npdm').write_bytes(b'META')
        existing_build = self.root / '0100000000000000_build'
        (existing_build / 'extract/v0/ExeFS').mkdir(parents=True)
        (existing_build / 'extract/v0/ExeFS/main.npdm').write_bytes(b'META')

        for folder in (dump_base, dump_flat, dump_upd):
            self.assertTrue(library.is_dump_folder(folder), folder)
            self.assertTrue(library.is_game_folder(folder), folder)
            self.assertFalse(library.is_mods_folder(folder), folder)
            self.assertFalse(library.requires_keys([str(folder)]), folder)
        self.assertTrue(library.is_existing_build_folder(existing_build))
        self.assertTrue(library.is_game_folder(existing_build))
        self.assertFalse(library.is_mods_folder(existing_build))
        self.assertFalse(library.requires_keys([str(existing_build)]))

        # Switch mods folders must still be classified as mods, not game dumps
        mods_named = self.root / 'mods'; mods_named.mkdir()
        mods_romfs = self.root / 'my_romfs_mod'; (mods_romfs / 'romfs').mkdir(parents=True)
        mods_ips = self.root / 'my_ips_mod'; (mods_ips / 'exefs').mkdir(parents=True); (mods_ips / 'exefs/a.ips').write_bytes(b'PATCHEOF')
        mods_pchtxt = self.root / 'my_pchtxt'; mods_pchtxt.mkdir(); (mods_pchtxt / '1.0.0.pchtxt').write_text('@enabled\n')
        for mf in (mods_named, mods_romfs, mods_ips, mods_pchtxt):
            self.assertFalse(library.is_game_folder(mf), mf)
            self.assertTrue(library.is_mods_folder(mf), mf)

        # Selection, option persistence, direct stage_folder passthrough, and legacy library.json compatibility
        builds_root = self.root / 'ExternalBuilds'; builds_root.mkdir()
        prefs = dict(build_root=str(builds_root), work_dir='', shader_files=True, aoc_dir='', program='0', package='v65536')
        game = self.lib.remember(library.selection([existing_build], prefs))
        self.assertEqual(game['title_id'], '0100000000000000')
        self.assertEqual(game['options']['build_root'], str(builds_root))
        self.assertTrue(game['options']['shader_files'])
        self.assertEqual(game['options']['program'], '0')
        self.assertEqual(game['options']['package'], 'v65536')
        self.assertEqual(library.stage_folder([dump_base]), (dump_base.resolve(), None))
        self.assertEqual(library.stage_folder([existing_build]), (existing_build.resolve(), None))

        # Cache discovery inside custom Builds Folder and Work Dir
        game_br = library.selection([self.base], {'build_root': str(builds_root)})
        game_br['build'] = str(builds_root / (game_br['title_id'] + '_build'))
        db_br = Path(game_br['build']) / 'shader/cache/cas-112233445566.db'
        db_br.parent.mkdir(parents=True)
        db_br.touch()
        found_br = [p for _, files in library.cache_groups([game_br], self.root) for p in files]
        self.assertIn(db_br, found_br)

        custom_wd = self.root / 'CustomWorkDir'
        game_wd = library.selection([self.base], {'work_dir': str(custom_wd)})
        game_wd['build'] = str(custom_wd)
        db_wd = custom_wd / 'shader/cache/cas-aabbccddeeff.db'
        db_wd.parent.mkdir(parents=True)
        db_wd.touch()
        found_wd = [p for _, files in library.cache_groups([game_wd], self.root) for p in files]
        self.assertIn(db_wd, found_wd)

        # Legacy library.json entry missing new keys loads cleanly
        legacy_path = self.root / 'legacy_library.json'
        legacy_data = {
            'games': {'abc': {'id': 'abc', 'files': [str(self.base)], 'title_id': '0100000000000000',
                              'name': 'Legacy', 'version': '', 'options': {'split': False, 'lang': 'Auto'}}},
            'queue': [], 'history': [],
        }
        library.save(legacy_path, legacy_data)
        legacy_lib = library.Library(legacy_path)
        self.assertIn('0100000000000000', legacy_lib.games)
        self.assertEqual(legacy_lib.games['0100000000000000']['name'], 'Legacy')

    def test_gui_build_cli_args_and_launch_validation(self):
        spec = importlib.util.spec_from_loader('gui_cli_test', SourceFileLoader('gui_cli_test', str(WIN / 'gui.pyw')))
        assert spec is not None and spec.loader is not None
        gui: Any = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gui)

        # --build-root emitted when work_dir is empty; --work-dir overrides --build-root
        cmd1 = gui.build_cli_args(
            self.root / 'Dump', keys=self.root / 'prod.keys', needs_keys=False,
            split=True, shader_files=True, build_root='D:/NXBuilds',
            aoc_dir='D:/DLC', program=0, package='v65536',
        )
        self.assertNotIn('-k', cmd1)
        self.assertIn('--build-root', cmd1)
        self.assertEqual(cmd1[cmd1.index('--build-root') + 1], 'D:/NXBuilds')
        self.assertNotIn('--work-dir', cmd1)
        self.assertIn('--shader-files', cmd1)
        self.assertIn('--aoc-dir', cmd1)
        self.assertEqual(cmd1[cmd1.index('--aoc-dir') + 1], 'D:/DLC')
        self.assertIn('--program', cmd1)
        self.assertEqual(cmd1[cmd1.index('--program') + 1], '0')
        self.assertIn('-p', cmd1)
        self.assertEqual(cmd1[cmd1.index('-p') + 1], 'v65536')

        cmd2 = gui.build_cli_args(
            self.root / 'Game', build_root='D:/NXBuilds', work_dir='E:/Work/Custom',
        )
        self.assertIn('--work-dir', cmd2)
        self.assertEqual(cmd2[cmd2.index('--work-dir') + 1], 'E:/Work/Custom')
        self.assertNotIn('--build-root', cmd2)

        # Validation guards
        missing = self.root / 'DisconnectedDrive'
        self.assertIsNotNone(gui.validate_launch_options(build_root=str(missing)))
        self.assertIsNotNone(gui.validate_launch_options(work_dir=str(missing / 'sub')))
        file_as_wd = self.root / 'not_a_dir.txt'; file_as_wd.write_text('x')
        self.assertIsNotNone(gui.validate_launch_options(work_dir=str(file_as_wd)))
        dlc_dir = self.root / 'dlc'; dlc_dir.mkdir()
        self.assertIsNotNone(gui.validate_launch_options(is_nup=False, aoc_dir=str(dlc_dir)))
        self.assertIsNone(gui.validate_launch_options(is_nup=True, aoc_dir=str(dlc_dir)))
        self.assertIsNotNone(gui.validate_launch_options(is_nup=True, aoc_dir=str(missing)))
        self.assertIsNotNone(gui.validate_launch_options(program='-1'))
        self.assertIsNotNone(gui.validate_launch_options(program='abc'))
        self.assertIsNone(gui.validate_launch_options(build_root=str(self.root), work_dir='', program='0'))

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_folder_picker_drop_and_disconnected_drive_guard(self):
        gui, app = self._make_gui_app()
        dump = self.root / 'GameDump'
        (dump / 'base/exefs').mkdir(parents=True)
        existing_build = self.root / '010015100B514000_build'
        (existing_build / 'extract/v0/ExeFS').mkdir(parents=True)
        mods_dir = self.root / 'my_mod'
        (mods_dir / 'romfs').mkdir(parents=True)
        builds_root = self.root / 'BuildsRoot'
        builds_root.mkdir()

        # 1. Choose folder accepts extracted dump without warning and enables Build IPA without prod.keys
        with mock.patch.object(gui.filedialog, 'askdirectory', return_value=str(dump)), \
             mock.patch.object(gui.messagebox, 'showwarning') as warn:
            app._add_folder()
            warn.assert_not_called()
        self.assertEqual(app.files, [str(dump)])
        self.assertEqual(app.btn.state, 'ready')

        # 2. Drag-and-drop distinguishes existing build folder vs Switch mods folder
        app._on_drop([str(existing_build), str(mods_dir)])
        self.assertEqual(app.files, [str(existing_build)])
        self.assertEqual(app.mods_var.get(), str(mods_dir))
        self.assertEqual(app.btn.state, 'ready')

        # 3. Missing / disconnected Builds Folder blocks launch with warning and never spawns Popen
        app.build_root_var.set(str(self.root / 'UnpluggedDrive'))
        with mock.patch.object(gui.messagebox, 'showwarning') as warn, \
             mock.patch.object(gui.subprocess, 'Popen') as popen_mock:
            self.assertIsNone(app._start())
            warn.assert_called_once()
            self.assertIn('Builds Folder', warn.call_args[0][1])
            popen_mock.assert_not_called()

        # 4. Invalid --program and non-NUP --aoc-dir block launch before spawning Popen
        app.build_root_var.set(str(builds_root))
        app.program_var.set('-2')
        with mock.patch.object(gui.messagebox, 'showwarning') as warn, \
             mock.patch.object(gui.subprocess, 'Popen') as popen_mock:
            self.assertIsNone(app._start())
            warn.assert_called_once()
            popen_mock.assert_not_called()

        app.program_var.set('')
        dlc_dir = self.root / 'dlc'; dlc_dir.mkdir()
        app.aoc_dir_var.set(str(dlc_dir))
        with mock.patch.object(gui.messagebox, 'showwarning') as warn, \
             mock.patch.object(gui.subprocess, 'Popen') as popen_mock:
            self.assertIsNone(app._start())
            warn.assert_called_once()
            self.assertIn('--aoc-dir', warn.call_args[0][1])
            popen_mock.assert_not_called()

        # 5. Valid dump folder build passes folder directly with --build-root, --shader-files, -p and no -k
        app.aoc_dir_var.set('')
        app.shader_files_var.set(True)
        app.package_var.set('v0')
        popen_cmds = []
        def fake_popen(cmd, **kwargs):
            popen_cmds.append(cmd)
            proc = mock.Mock()
            proc.stdout = [json.dumps(dict(ev='say', msg='done: out.ipa'))]
            proc.wait.return_value = 0
            return proc
        with mock.patch.object(gui.subprocess, 'Popen', side_effect=fake_popen):
            self.assertTrue(app._start())
            deadline = time.monotonic() + 5
            while not app.library.history and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
        self.assertEqual(len(popen_cmds), 1)
        cmd = popen_cmds[0]
        self.assertIn(str(existing_build), cmd)
        self.assertNotIn('-k', cmd)
        self.assertIn('--build-root', cmd)
        self.assertEqual(cmd[cmd.index('--build-root') + 1], str(builds_root))
        self.assertIn('--shader-files', cmd)
        self.assertIn('-p', cmd)
        self.assertEqual(cmd[cmd.index('-p') + 1], 'v0')

        # 6. Settings persist across restart
        saved = json.loads((self.root / 'settings.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['build_root'], str(builds_root))
        self.assertTrue(saved['shader_files'])
        self.assertEqual(saved['package'], 'v0')

    def test_mods_selection_persistence_and_queue_isolation(self):
        game_a = self.lib.remember(library.selection([self.base], {
            'mods_selected': ['mod_b', 'mod_a'],
            'mods_order': ['mod_b', 'mod_c', 'mod_a'],
        }))
        self.lib.enqueue(game_a)
        # Mutate game_a's options after enqueuing; queued snapshot must stay isolated
        game_a['options']['mods_selected'].append('mod_c')
        game_a['options']['mods_order'].reverse()
        self.lib.save()

        reloaded = library.Library(self.path)
        self.assertEqual(reloaded.queue[0]['options']['mods_selected'], ['mod_b', 'mod_a'])
        self.assertEqual(reloaded.queue[0]['options']['mods_order'], ['mod_b', 'mod_c', 'mod_a'])
        self.assertEqual(reloaded.games[game_a['id']]['options']['mods_selected'], ['mod_b', 'mod_a', 'mod_c'])

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_mod_manager_dialog_and_queue_forwarding(self):
        gui, app = self._make_gui_app()
        game1_dir = self.root / 'game1'; game1_dir.mkdir()
        game2_dir = self.root / 'game2'; game2_dir.mkdir()
        nup1 = game1_dir / 'GameOne [0100000000001000].nup'; nup1.write_bytes(b'g1')
        nup2 = game2_dir / 'GameTwo [0100000000002000].nup'; nup2.write_bytes(b'g2')

        # Build dir with synthetic 0x50-byte NSO header for game1
        match_bid = '11223344556677881122334455667788'
        bad_bid = 'ffeeddccbbaa9988ffeeddccbbaa9988'
        build1 = game1_dir / '0100000000001000_build'
        exefs1 = build1 / 'extract/v0/ExeFS'; exefs1.mkdir(parents=True)
        hdr = bytearray(0x50); hdr[0:4] = b'NSO0'; hdr[0x40:0x50] = bytes.fromhex(match_bid)
        (exefs1 / 'main').write_bytes(bytes(hdr))

        mods1 = game1_dir / 'mods'
        (mods1 / '01_fps/exefs').mkdir(parents=True)
        (mods1 / '01_fps/exefs/fps.pchtxt').write_text(f'@nsobid-{match_bid}\n@enabled\n00000100 1F2003D5\n', encoding='utf-8')
        (mods1 / '02_old/exefs').mkdir(parents=True)
        (mods1 / '02_old/exefs' / f'{bad_bid}.ips').write_bytes(b'PATCHEOF')
        (mods1 / '03_tex/romfs/data').mkdir(parents=True)
        (mods1 / '03_tex/romfs/data/a.bin').write_bytes(b'tex')

        mods2 = game2_dir / 'mods'
        (mods2 / 'mod_x/romfs').mkdir(parents=True)
        (mods2 / 'mod_x/romfs/x.bin').write_bytes(b'x')
        (mods2 / 'mod_y/romfs').mkdir(parents=True)
        (mods2 / 'mod_y/romfs/y.bin').write_bytes(b'y')

        app.files = [str(nup1)]
        app._remember()
        app._refresh()
        self.assertIn('3 of 3 mods enabled', app.mods_lbl.cget('text'))

        win = app._manage_mods()
        self.assertEqual([r['id'] for r in win._rows], ['01_fps', '02_old', '03_tex'])
        self.assertEqual([r['status'] for r in win._rows], ['Matched', 'Mismatched', '—'])
        # Disable mismatched mod and move 03_tex before 01_fps
        win._rows[1]['var'].set(False)
        win._move(2, -1)
        win._move(1, -1)
        win._save()
        app.update()

        self.assertEqual(app.mods_order, ['03_tex', '01_fps', '02_old'])
        self.assertEqual(app.mods_selected, ['03_tex', '01_fps'])
        self.assertIn('2 of 3 mods enabled', app.mods_lbl.cget('text'))
        self.assertEqual(app.library.games[library.key([str(nup1)])]['options']['mods_selected'], ['03_tex', '01_fps'])
        app._remember(enqueue=True)

        # Queue game2 with a different mod selection
        app._new_game()
        app.files = [str(nup2)]
        app.mods_selected = ['mod_y']
        app.mods_order = ['mod_y', 'mod_x']
        app._remember(enqueue=True)

        launched = []
        def fake_popen(cmd, **kwargs):
            launched.append((cmd, kwargs['env']))
            proc = mock.Mock()
            proc.stdout = [json.dumps(dict(ev='say', msg='done: game.ipa'))]
            proc.wait.return_value = 0
            return proc

        with mock.patch.object(gui.subprocess, 'Popen', side_effect=fake_popen):
            app.running_queue = True
            app._next()
            deadline = time.monotonic() + 5
            while len(launched) < 2 and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
        self.assertEqual(len(launched), 2)
        self.assertEqual(json.loads(launched[0][1]['NXW_MODS_LIST']), ['03_tex', '01_fps'])
        self.assertEqual(json.loads(launched[1][1]['NXW_MODS_LIST']), ['mod_y'])
        self.assertIn('--mods-list', launched[0][0])
        self.assertIn('--mods-list', launched[1][0])

    def test_extended_cache_groups_and_staging_cleanup(self):
        self.base.write_bytes(b'original-base-data')
        self.update.write_bytes(b'original-update-data')
        game = library.selection([self.base], {})
        build_dir = self.root / (game['title_id'] + '_build')
        game['build'] = str(build_dir)
        finished_ipa = self.root / 'Finished.ipa'
        finished_ipa.write_bytes(b'ipa-bytes')
        game['ipa'] = str(finished_ipa)

        # Populate extract/ and nsp/ with nested files, plus a symlink and live sqlite DB
        ext_file = build_dir / 'extract/v0/RomFS.img'
        nsp_file = build_dir / 'nsp/converted.nsp'
        live_db = build_dir / 'extract/live.db'
        live_wal = Path(str(live_db) + '-wal')
        ext_file.parent.mkdir(parents=True)
        nsp_file.parent.mkdir(parents=True)
        ext_file.write_bytes(b'e' * 2048)
        nsp_file.write_bytes(b'n' * 1024)
        live_db.write_bytes(b'db')
        live_wal.write_bytes(b'wal')

        # Create a *_nxw staging folder with a recorded copy, a hard link, and an unrelated file
        with mock.patch.object(os, 'link', side_effect=OSError):
            staging_dir, copied = library.stage_folder([self.base])
            self.assertEqual(copied, [self.base.name])
        unrelated = staging_dir / 'keep_me.txt'
        unrelated.write_text('user note')

        groups = dict(library.cache_groups([game], self.root))
        ext_key = game['name'] + ' · extracted game files'
        nsp_key = game['name'] + ' · converted NSPs'
        stage_key = game['name'] + ' · staged copies'
        self.assertIn(ext_file, groups[ext_key])
        self.assertNotIn(live_db, groups[ext_key])
        self.assertIn(nsp_file, groups[nsp_key])
        self.assertEqual(groups[stage_key], [staging_dir / self.base.name])

        # Clear all discovered cache files + try injecting original input & unrelated file
        to_clear = groups[ext_key] + groups[nsp_key] + groups[stage_key] + [self.base, finished_ipa, unrelated, live_db]
        library.clear_cache([game], to_clear, self.root)

        self.assertFalse(ext_file.exists())
        self.assertFalse(nsp_file.exists())
        self.assertFalse((build_dir / 'nsp').exists())
        self.assertTrue(live_db.exists() and live_wal.exists())
        self.assertTrue(self.base.exists() and finished_ipa.exists())
        self.assertFalse((staging_dir / self.base.name).exists())
        self.assertFalse((staging_dir / '.nxnative-copies.json').exists())
        self.assertTrue(unrelated.exists() and staging_dir.exists())

        # Remove unrelated file and test hard-link staging cleanup removes empty *_nxw dir
        unrelated.unlink()
        staging_dir.rmdir()
        hard_stage, copied2 = library.stage_folder([self.base])
        self.assertEqual(copied2, [])
        self.assertTrue((hard_stage / self.base.name).samefile(self.base))
        groups2 = dict(library.cache_groups([game], self.root))
        self.assertEqual(groups2[stage_key], [hard_stage / self.base.name])
        library.clear_cache([game], groups2[stage_key], self.root)
        self.assertFalse(hard_stage.exists())
        self.assertTrue(self.base.exists())

    def test_cleanable_build_folder_and_safe_remove_dir_guardrails(self):
        self.base.write_bytes(b'game-bytes')
        game = library.selection([self.base], {})
        build_dir = self.root / (game['title_id'] + '_build')
        (build_dir / 'extract').mkdir(parents=True)
        (build_dir / 'extract/data.bin').write_bytes(b'abc')
        game['build'] = str(build_dir)
        out_ipa = self.root / 'Game.ipa'
        out_ipa.write_bytes(b'ipa')
        game['ipa'] = str(out_ipa)

        self.assertEqual(library.cleanable_build_folder(game), build_dir)

        # Withheld when split=True
        split_game = dict(game, options=dict(game['options'], split=True))
        self.assertIsNone(library.cleanable_build_folder(split_game))

        # Withheld when run/ or xcode/DmIOS.xcodeproj exists
        run_dir = build_dir / 'run'
        run_dir.mkdir()
        self.assertIsNone(library.cleanable_build_folder(game))
        run_dir.rmdir()

        xcode_proj = build_dir / 'xcode/DmIOS.xcodeproj'
        xcode_proj.parent.mkdir(parents=True)
        xcode_proj.mkdir()
        self.assertIsNone(library.cleanable_build_folder(game))
        xcode_proj.rmdir()
        xcode_proj.parent.rmdir()

        # Withheld when output IPA or raw input is inside build folder
        ipa_inside = dict(game, ipa=str(build_dir / 'Game.ipa'))
        self.assertIsNone(library.cleanable_build_folder(ipa_inside))
        input_inside = dict(game, files=[str(build_dir / self.base.name)])
        self.assertIsNone(library.cleanable_build_folder(input_inside))

        # Withheld when live SQLite DB exists inside build folder
        db = build_dir / 'shader/cache/cas.db'
        db.parent.mkdir(parents=True)
        db.touch()
        shm = Path(str(db) + '-shm')
        shm.touch()
        self.assertIsNone(library.cleanable_build_folder(game))
        shm.unlink()

        # Path traversal outside game folder is rejected
        outside = self.root.parent / (game['title_id'] + '_build')
        traversal = dict(game, build=str(build_dir / '..' / '..' / outside.name))
        self.assertIsNone(library.cleanable_build_folder(traversal))

        # safe_remove_dir blocks symlink inside target and path traversal
        if hasattr(os, 'symlink'):
            link = build_dir / 'escape'
            try:
                link.symlink_to(self.root)
            except OSError:
                link = None
            if link is not None:
                with self.assertRaises(OSError):
                    library.safe_remove_dir(build_dir, [self.root], [self.base, out_ipa])
                link.unlink()

        # Valid clean removes build folder and preserves game input & IPA
        deleted = library.clean_build_folder([game], game)
        self.assertEqual(deleted, build_dir)
        self.assertFalse(build_dir.exists())
        self.assertTrue(self.base.exists() and out_ipa.exists())

    def test_delete_extracted_cli_args_and_split_guard(self):
        spec = importlib.util.spec_from_loader('gui_cli_test', SourceFileLoader('gui_cli_test', str(WIN / 'gui.pyw')))
        assert spec is not None and spec.loader is not None
        gui: Any = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gui)

        cmd_single = gui.build_cli_args('D:/Games/Test', delete_extracted=True, split=False)
        self.assertIn('--no-keep-extracted', cmd_single)

        cmd_split = gui.build_cli_args('D:/Games/Test', delete_extracted=True, split=True)
        self.assertIn('--romfs', cmd_split)
        self.assertNotIn('--no-keep-extracted', cmd_split)

        cmd_default = gui.build_cli_args('D:/Games/Test', delete_extracted=False, split=False)
        self.assertNotIn('--no-keep-extracted', cmd_default)

    def test_stage_folder_disk_space_preflight_blocks_before_copy(self):
        self.base.write_bytes(b'x' * 4096)
        self.update.touch()
        low = mock.Mock(free=1024)
        with mock.patch.object(os, 'link', side_effect=OSError), \
             mock.patch.object(library.shutil, 'disk_usage', return_value=low), \
             mock.patch.object(library.shutil, 'copy2') as copy_mock:
            with self.assertRaises(OSError) as ctx:
                library.stage_folder([self.base])
            self.assertIn('Not enough free space', str(ctx.exception))
            copy_mock.assert_not_called()
        staged = next(self.root.glob('*_nxw'))
        self.assertEqual(list(staged.iterdir()), [])

    def test_preflight_build_storage_external_drive_and_low_space(self):
        # Disconnected external game drive
        missing_drive = r'Z:\MissingGame\Base [0100000000000000].nsp' if os.name == 'nt' else '/mnt/nxnative_disconnected_drive/Base [0100000000000000].nsp'
        with self.assertRaises(OSError) as ctx:
            library.preflight_build_storage([missing_drive])
        self.assertIn('not connected', str(ctx.exception))

        # Disconnected custom output drive
        self.base.write_bytes(b'data')
        missing_out = r'Z:\Out\Game.ipa' if os.name == 'nt' else '/Volumes/nxnative_disconnected_out/Game.ipa'
        with self.assertRaises(OSError) as ctx:
            library.preflight_build_storage([self.base], out=missing_out)
        self.assertIn('not connected', str(ctx.exception))

        # Insufficient free space on build volume
        with mock.patch.object(library.shutil, 'disk_usage', return_value=mock.Mock(free=1024)):
            with self.assertRaises(OSError) as ctx:
                library.preflight_build_storage([self.base])
            self.assertIn('Not enough free space', str(ctx.exception))

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_delete_extracted_toggle_and_persistence(self):
        gui, app = self._make_gui_app()
        self.assertEqual(str(app.delete_extracted_chk.cget('state')), 'normal')
        app.delete_extracted_var.set(True)
        app._save_prefs()
        saved = json.loads(gui.SETTINGS.read_text(encoding='utf-8'))
        self.assertTrue(saved['delete_extracted'])

        app._set_split(True)
        self.assertEqual(str(app.delete_extracted_chk.cget('state')), 'disabled')
        self.assertIn('separate RomFS', app.delete_extracted_hint.cget('text'))

        app._set_split(False)
        self.assertEqual(str(app.delete_extracted_chk.cget('state')), 'normal')

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_clean_build_folder_in_library_and_history_off_ui_thread(self):
        gui, app = self._make_gui_app()
        self.base.write_bytes(b'keep-game')
        game = app.library.remember(library.selection([self.base], {}))
        build_dir = self.root / (game['title_id'] + '_build')
        (build_dir / 'extract').mkdir(parents=True)
        (build_dir / 'extract/file.bin').write_bytes(b'1234')
        game['build'] = str(build_dir)
        app.library.save()
        app.library.finish(game, 'Ready', 12, [], str(self.root / 'out.ipa'))

        main_tid = threading.get_ident()
        clean_threads = []
        orig_clean = library.clean_build_folder

        def wrapped_clean(games, target_game):
            clean_threads.append(threading.get_ident())
            return orig_clean(games, target_game)

        def find_button(window, text):
            for w in window.winfo_children():
                if w.winfo_class() == 'Button' and w.cget('text') == text:
                    return w
                found = find_button(w, text)
                if found is not None:
                    return found
            return None

        # Library view
        with mock.patch.object(gui.library, 'clean_build_folder', side_effect=wrapped_clean), \
             mock.patch.object(gui.messagebox, 'askyesno', return_value=True) as ask:
            app._browse('Library')
            btn = find_button(app.browser, 'Clean build folder')
            self.assertIsNotNone(btn)
            assert btn is not None
            self.assertEqual(str(btn.cget('state')), 'normal')
            btn.invoke()
            ask.assert_called_once()
            self.assertIn(str(build_dir), ask.call_args[0][1])
            deadline = time.monotonic() + 5
            while (app.cleaning or build_dir.exists()) and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertFalse(app.cleaning)
            self.assertFalse(build_dir.exists())
            self.assertTrue(self.base.exists())
            self.assertTrue(clean_threads and clean_threads[0] != main_tid)
            self.assertEqual(str(btn.cget('state')), 'disabled')

        # History view + window close mid-clean safety
        (build_dir / 'extract').mkdir(parents=True)
        (build_dir / 'extract/file2.bin').write_bytes(b'5678')
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def slow_clean(games, target_game):
            entered.set()
            release.wait(5)
            return orig_clean(games, target_game)

        with mock.patch.object(gui.library, 'clean_build_folder', side_effect=slow_clean), \
             mock.patch.object(gui.messagebox, 'askyesno', return_value=True):
            app._browse('History')
            btn2 = find_button(app.browser, 'Clean build folder')
            self.assertIsNotNone(btn2)
            assert btn2 is not None
            self.assertEqual(str(btn2.cget('state')), 'normal')
            btn2.invoke()
            self.assertTrue(entered.wait(2))
            self.assertTrue(app.cleaning)
            app.browser.destroy()
            release.set()
            deadline = time.monotonic() + 5
            while app.cleaning and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertFalse(app.cleaning)
            self.assertFalse(build_dir.exists())

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_start_refuses_disconnected_drive_and_low_space(self):
        gui, app = self._make_gui_app()
        keys = self.root / 'prod.keys'
        keys.write_text('key=0\n')
        app.keys = str(keys)

        # 1. Disconnected external drive
        missing_drive = r'Z:\Disconnected\Base [0100000000000000].nsp' if os.name == 'nt' else '/mnt/nxnative_disconnected_gui/Base [0100000000000000].nsp'
        app.files = [missing_drive]
        with mock.patch.object(gui.library, 'stage_folder') as stage_mock, \
             mock.patch.object(gui.subprocess, 'Popen') as popen_mock, \
             mock.patch.object(gui.messagebox, 'showerror') as showerror:
            self.assertFalse(app._start())
            stage_mock.assert_not_called()
            popen_mock.assert_not_called()
            showerror.assert_called_once()
            self.assertIn('not connected', showerror.call_args[0][1])

        # 2. Low free space on build volume
        self.base.write_bytes(b'game')
        app.files = [str(self.base)]
        with mock.patch.object(library.shutil, 'disk_usage', return_value=mock.Mock(free=1024)), \
             mock.patch.object(gui.library, 'stage_folder') as stage_mock, \
             mock.patch.object(gui.subprocess, 'Popen') as popen_mock, \
             mock.patch.object(gui.messagebox, 'showerror') as showerror:
            self.assertFalse(app._start())
            stage_mock.assert_not_called()
            popen_mock.assert_not_called()
            showerror.assert_called_once()
            self.assertIn('Not enough free space', showerror.call_args[0][1])

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_preflight_gating_and_optional_tools(self):
        gui, app = self._make_gui_app()
        nup = self.root / 'Sample.nup'
        nup.write_bytes(b'nup')
        app.files = [str(nup)]

        # Missing required tools block BuildButton, open doctor dialog, and never spawn Popen
        missing_req = [
            {'name': 'LLVM clang (20+)', 'ok': False, 'detail': '', 'how': 'Install LLVM', 'required': True, 'action_kind': 'setup', 'url': 'https://github.com/llvm/llvm-project/releases'},
            {'name': 'iPhoneOS SDK 26+', 'ok': False, 'detail': 'not found', 'how': 'Extract Xcode.xip', 'required': True, 'action_kind': 'extract_xip', 'url': 'https://developer.apple.com/download/all/'},
        ]
        app._doctor_done(missing_req)
        app.update()
        self.assertEqual(app.btn.state, 'blocked')
        self.assertIn('2 missing tools', app.btn.label)
        self.assertTrue(bool(app.tools_link.winfo_manager()))

        with mock.patch.object(gui.subprocess, 'Popen') as popen_mock:
            app.btn.command()
            app.update()
            popen_mock.assert_not_called()
            self.assertIsNotNone(app._doctor_win)
            self.assertTrue(app._doctor_win.winfo_exists())

            # Queued build pauses cleanly when required tools are missing
            app._remember(True)
            app.running_queue = True
            app._next()
            app.update()
            self.assertFalse(app.running_queue)
            popen_mock.assert_not_called()

        # Missing optional tools only (PIL, unicorn, glslang, glslangValidator) do NOT block builds
        optional_only = [
            {'name': 'LLVM clang (20+)', 'ok': True, 'detail': 'clang 20', 'how': '', 'required': True},
            {'name': 'python module PIL', 'ok': False, 'detail': '', 'how': 'pip install pillow', 'required': False, 'action_kind': 'setup'},
            {'name': 'python module unicorn', 'ok': False, 'detail': '', 'how': 'pip install unicorn', 'required': False, 'action_kind': 'setup'},
            {'name': 'glslang', 'ok': False, 'detail': 'not found', 'how': 'Vulkan SDK', 'required': False, 'action_kind': 'setup'},
            {'name': 'glslangValidator', 'ok': False, 'detail': 'not found', 'how': 'Vulkan SDK', 'required': False, 'action_kind': 'setup'},
        ]
        app._doctor_done(optional_only)
        app.update()
        self.assertEqual(app.btn.state, 'ready')
        self.assertEqual(app.btn.label, 'Build IPA')
        self.assertFalse(bool(app.tools_link.winfo_manager()))

        def fake_popen(*args, **kwargs):
            proc = mock.Mock()
            proc.stdout = [json.dumps(dict(ev='say', msg='done: sample.ipa'))]
            proc.wait.return_value = 0
            return proc

        with mock.patch.object(gui.subprocess, 'Popen', side_effect=fake_popen) as popen_mock:
            self.assertTrue(app._start())
            deadline = time.monotonic() + 5
            while app.proc and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            popen_mock.assert_called_once()

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_inline_failure_card_and_recovery_actions(self):
        gui, app = self._make_gui_app()
        nup = self.root / 'FailGame.nup'
        nup.write_bytes(b'nup')
        build_dir = self.root / '0100000000000000_build'
        logs_dir = build_dir / 'logs'
        logs_dir.mkdir(parents=True)
        app.files = [str(nup)]
        app._refresh()

        long_err = 'Metal shader compilation failed for pipeline state object ' + ('X' * 160) + ' — end of full error'
        popen_calls = []

        def fake_popen(*args, **kwargs):
            popen_calls.append(args)
            proc = mock.Mock()
            if len(popen_calls) == 1:
                proc.stdout = [
                    json.dumps(dict(ev='game', name='FailGame', title_id='0100000000000000', build=str(build_dir))),
                    json.dumps(dict(ev='stage', k=2, n=4, name='rewrite', step='patching')),
                    json.dumps(dict(ev='stage_end', k=2, name='rewrite', elapsed=3.2, ok=False)),
                    json.dumps(dict(ev='say', msg=f'[RED] {long_err}')),
                ]
                proc.wait.return_value = 2
            else:
                proc.stdout = [json.dumps(dict(ev='say', msg='done: FailGame.ipa'))]
                proc.wait.return_value = 0
            return proc

        with mock.patch.object(gui.subprocess, 'Popen', side_effect=fake_popen):
            self.assertTrue(app._start())
            deadline = time.monotonic() + 5
            while (app.proc or not app.last_error) and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            app.update()

            # Failure card is shown with failed stage, full (untruncated) error, and resolved logs path
            self.assertTrue(bool(app.err_card.winfo_manager()))
            self.assertIn('Rewriting game code', app.err_title.cget('text'))
            self.assertEqual(app.err_msg.cget('text'), long_err)
            self.assertIn(str(logs_dir), app.err_logs.cget('text'))
            log_text = app.log.get('1.0', 'end')
            self.assertIn(str(logs_dir), log_text)
            self.assertNotIn('<TitleID>_build\\logs', log_text)

            # Open logs uses _reveal_in_folder with actual <build>/logs
            with mock.patch.object(app, '_reveal_in_folder') as reveal:
                app.err_open_logs.command()
                reveal.assert_called_once_with(logs_dir)

            # Copy error copies stage, full error, and log path to clipboard
            app.err_copy.command()
            clip = app.clipboard_get()
            self.assertIn('Rewriting game code', clip)
            self.assertIn(long_err, clip)
            self.assertIn(str(logs_dir), clip)

            # Check tools opens toolchain dialog
            app.err_check_tools.command()
            app.update()
            self.assertIsNotNone(app._doctor_win)
            self.assertTrue(app._doctor_win.winfo_exists())
            app._doctor_win.destroy()

            # Retry build starts a new build and hides the failure card
            app.err_retry.command()
            self.assertFalse(bool(app.err_card.winfo_manager()))
            deadline = time.monotonic() + 5
            while app.proc and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertEqual(len(popen_calls), 2)

        # Hiding card on _new_game / _after_pick
        app.err_card.pack(fill='x')
        app._new_game()
        self.assertFalse(bool(app.err_card.winfo_manager()))

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_structured_doctor_dialog_rows_and_actions(self):
        gui, app = self._make_gui_app()
        app.doctor_results = [
            {'name': 'Python 3.12+', 'ok': True, 'detail': '3.14.0', 'how': '', 'required': True, 'action_kind': 'url', 'url': 'https://www.python.org/downloads/'},
            {'name': 'iPhoneOS SDK 26+', 'ok': False, 'detail': 'not found', 'how': 'Extract Xcode.xip', 'required': True, 'action_kind': 'extract_xip', 'url': 'https://developer.apple.com/download/all/'},
            {'name': 'Metal compiler (iphoneos)', 'ok': False, 'detail': 'not found', 'how': 'Apple Metal tools', 'required': True, 'action_kind': 'url', 'url': 'https://developer.apple.com/download/all/?q=metal'},
            {'name': 'LLVM clang (20+)', 'ok': False, 'detail': '', 'how': 'Install LLVM', 'required': True, 'action_kind': 'setup', 'url': 'https://github.com/llvm/llvm-project/releases'},
            {'name': 'python module PIL', 'ok': False, 'detail': '', 'how': 'pip install pillow', 'required': False, 'action_kind': 'setup'},
        ]
        with mock.patch.object(gui.os, 'name', 'nt'), \
             mock.patch.object(app, '_extract_xip') as xip_mock, \
             mock.patch.object(gui.webbrowser, 'open') as web_mock, \
             mock.patch.object(app, '_setup') as setup_mock:
            app._open_doctor()
            app.update()
            win = app._doctor_win
            self.assertIsNotNone(win)

            def walk(w):
                yield w
                for c in w.winfo_children():
                    yield from walk(c)

            all_widgets = list(walk(app._doctor_list))
            # No raw tk.Text widget and no CLI ASCII markers
            self.assertFalse(any(isinstance(w, gui.tk.Text) for w in all_widgets))
            label_texts = [w.cget('text') for w in all_widgets if isinstance(w, gui.tk.Label)]
            for marker in ('[ok ]', '[MISS]', '[opt ]'):
                self.assertFalse(any(marker in t for t in label_texts), f'unexpected ASCII marker {marker}')

            # Structured Surface rows exist for every check
            rows = [w for w in app._doctor_list.winfo_children() if isinstance(w, gui.Surface)]
            self.assertEqual(len(rows), 5)

            # Per-tool interactive buttons trigger extract_xip, webbrowser.open, and _setup
            ghosts = [w for w in all_widgets if isinstance(w, gui.Ghost)]
            by_text = {g.text: g for g in ghosts}
            self.assertIn('Extract Xcode.xip…', by_text)
            self.assertIn('Download', by_text)
            self.assertIn('Install', by_text)

            by_text['Extract Xcode.xip…'].command()
            xip_mock.assert_called_once()
            by_text['Download'].command()
            web_mock.assert_called_once_with('https://developer.apple.com/download/all/?q=metal')
            by_text['Install'].command()
            setup_mock.assert_called_once()
            win.destroy()

    def _make_ipa(self, path, chain=None, commit=None, app_dir='DmIOS.app'):
        pl = {'CFBundleIdentifier': 'org.nxnativewindows.test'}
        if chain is not None:
            pl['DMChain'] = chain
        if commit is not None:
            pl['DMCommit'] = commit
        with zipfile.ZipFile(path, 'w') as zf:
            zf.writestr(f'Payload/{app_dir}/Info.plist', plistlib.dumps(pl, fmt=plistlib.FMT_BINARY))
        return path

    def test_title_id_keying_patch_update_move_and_fallback(self):
        self.base.touch()
        self.update.touch()
        opts = {'icon': str(self.root / 'icon.png'), 'lang': 'ja', 'bundle_id': 'org.custom.app',
                'mods_dir': str(self.root / 'mods'), 'split': True, 'show_fps': False}
        game = self.lib.remember(library.selection([self.base, self.update], opts))
        self.assertEqual(game['id'], '0100000000000000')
        self.lib.finish(game, 'Ready', 120, [], str(self.root / 'game.ipa'))

        # Replacing update with a newer patch resolves to the same title ID and updates version/files
        update_v2 = self.root / 'Update [0100000000000800] [v131072].nsp'
        update_v2.touch()
        self.assertEqual(library.key([self.base, update_v2]), '0100000000000000')
        synced = self.lib.sync_selection([self.base, update_v2])
        self.assertIsNotNone(synced)
        assert synced is not None
        self.assertEqual(len(self.lib.games), 1)
        self.assertEqual(synced['version'], 'v131072')
        self.assertEqual(synced['files'], [str(self.base), str(update_v2)])
        self.assertEqual(synced['options']['lang'], 'ja')
        self.assertEqual(synced['options']['bundle_id'], 'org.custom.app')
        self.assertTrue(synced['options']['split'])
        self.assertEqual(self.lib.estimate(synced['id'], 20), 100)

        # Moving game folder to another directory updates paths in place without duplicate rows
        moved_dir = self.root / 'drive_d' / 'MyGame'
        moved_dir.mkdir(parents=True)
        moved_base = moved_dir / self.base.name
        moved_upd = moved_dir / update_v2.name
        moved_base.touch()
        moved_upd.touch()
        synced2 = self.lib.sync_selection([moved_base, moved_upd])
        self.assertIsNotNone(synced2)
        assert synced2 is not None
        self.assertEqual(len(self.lib.games), 1)
        self.assertEqual(synced2['files'], [str(moved_base), str(moved_upd)])
        self.assertEqual(synced2['options']['icon'], opts['icon'])
        self.assertEqual(self.lib.estimate(synced2['id'], 30), 90)

        # Untagged file falls back to 24-char path hash
        untagged = self.root / 'Mystery.nup'
        untagged.touch()
        u_key = library.key([untagged])
        self.assertEqual(len(u_key), 24)
        self.assertEqual(u_key, library.path_hash([untagged]))

    def test_legacy_migration_and_duplicate_merge(self):
        old_v1_base = self.root / 'v1' / 'Game [0100ABCD00000000].nsp'
        old_v2_base = self.root / 'v2' / 'Game [0100ABCD00000000].nsp'
        old_v2_upd = self.root / 'v2' / 'Game [0100ABCD00000800] [v131072].nsp'
        for p in (old_v1_base, old_v2_base, old_v2_upd):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch()
        untagged = self.root / 'NoTag.nup'
        untagged.touch()

        h1 = library.path_hash([old_v1_base])
        h2 = library.path_hash([old_v2_base, old_v2_upd])
        hu = library.path_hash([untagged])
        legacy_data = {
            'games': {
                h1: {
                    'id': h1, 'files': [str(old_v1_base)], 'title_id': '0100ABCD00000000',
                    'name': 'Test Game', 'version': 'v0', 'status': 'Ready', 'when': 1000.0,
                    'elapsed': 90.0, 'ipa': str(self.root / 'old.ipa'), 'cover': str(self.root / 'cover.jpg'),
                    'options': dict(library.DEFAULTS, lang='fr', split=False),
                },
                h2: {
                    'id': h2, 'files': [str(old_v2_base), str(old_v2_upd)], 'title_id': '',
                    'name': 'Test Game', 'version': 'v131072', 'status': 'Ready', 'when': 2000.0,
                    'elapsed': 60.0, 'ipa': str(self.root / 'new.ipa'),
                    'options': dict(library.DEFAULTS, lang='ja', split=True),
                },
                hu: {
                    'id': hu, 'files': [str(untagged)], 'title_id': '',
                    'name': 'NoTag', 'version': '', 'options': dict(library.DEFAULTS),
                },
            },
            'queue': [
                {'id': h1, 'files': [str(old_v1_base)], 'title_id': '0100ABCD00000000', 'name': 'Test Game', 'options': dict(library.DEFAULTS)},
                {'id': h2, 'files': [str(old_v2_base), str(old_v2_upd)], 'title_id': '', 'name': 'Test Game', 'options': dict(library.DEFAULTS)},
            ],
            'history': [
                {'id': h2, 'title_id': '', 'files': [str(old_v2_base), str(old_v2_upd)], 'status': 'Ready', 'elapsed': 60.0},
                {'id': h1, 'title_id': '0100ABCD00000000', 'files': [str(old_v1_base)], 'status': 'Ready', 'elapsed': 90.0},
            ],
        }
        library.save(self.path, legacy_data)
        migrated = library.Library(self.path)

        self.assertIn('0100ABCD00000000', migrated.games)
        self.assertNotIn(h1, migrated.games)
        self.assertNotIn(h2, migrated.games)
        self.assertIn(hu, migrated.games)
        merged = migrated.games['0100ABCD00000000']
        self.assertEqual(merged['id'], '0100ABCD00000000')
        self.assertEqual(merged['version'], 'v131072')
        self.assertEqual(merged['ipa'], str(self.root / 'new.ipa'))
        self.assertEqual(merged['cover'], str(self.root / 'cover.jpg'))
        self.assertEqual(merged['options']['lang'], 'ja')
        self.assertTrue(merged['options']['split'])
        # Both legacy history entries preserved for ETA estimation: avg(60, 90) = 75 -> 75 - 15 = 60
        self.assertEqual(migrated.estimate('0100ABCD00000000', 15), 60)
        # Queue deduplicated and remapped to canonical title ID
        self.assertEqual(len(migrated.queue), 1)
        self.assertEqual(migrated.queue[0]['id'], '0100ABCD00000000')
        # Migrated state persisted to disk
        persisted = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertIn('0100ABCD00000000', persisted['games'])

    def test_rekey_untagged_entry_on_authoritative_title_id(self):
        nup = self.root / 'Mystery.nup'
        nup.touch()
        game = self.lib.remember(library.selection([nup], {'lang': 'de'}))
        old_id = game['id']
        self.assertEqual(len(old_id), 24)
        self.lib.enqueue(game)
        self.lib.history.append({'id': old_id, 'title_id': '', 'status': 'Ready', 'elapsed': 80.0})
        self.lib.save()

        new_id = self.lib.rekey(old_id, '0400f43008c44001', game)
        self.assertEqual(new_id, '0400F43008C44001')
        self.assertNotIn(old_id, self.lib.games)
        self.assertIn(new_id, self.lib.games)
        self.assertEqual(game['id'], new_id)
        self.assertEqual(self.lib.queue[0]['id'], new_id)
        self.assertEqual(self.lib.history[0]['id'], new_id)
        self.assertEqual(self.lib.estimate(new_id, 20), 60)

    def test_stage_folder_isolates_distinct_selections_for_same_title_id(self):
        upd1 = self.root / 'Update1 [0100000000000800] [v65536].nsp'
        upd2 = self.root / 'Update2 [0100000000000800] [v131072].nsp'
        for p, data in ((self.base, b'base'), (upd1, b'v1'), (upd2, b'v2')):
            p.write_bytes(data)
        self.assertEqual(library.key([self.base, upd1]), library.key([self.base, upd2]))
        dir1, _ = library.stage_folder([self.base, upd1])
        dir2, _ = library.stage_folder([self.base, upd2])
        self.assertNotEqual(dir1, dir2)
        self.assertTrue((dir1 / upd1.name).exists())
        self.assertFalse((dir1 / upd2.name).exists())
        self.assertTrue((dir2 / upd2.name).exists())
        self.assertFalse((dir2 / upd1.name).exists())

    def test_freshness_states_git_fallback_and_ipa_stamp_cache(self):
        freshness.clear_cache()
        repo = self.root / 'repo'
        hdr = repo / 'dm/gfx/nvn/dmsh_chain.h'
        hdr.parent.mkdir(parents=True)
        hdr.write_text('#define DMSH_CHAIN "aaaa11112222"\n', encoding='utf-8')

        def fake_git(args):
            if args == ['rev-parse', '--short=12', 'HEAD']:
                return (0, '111122223333\n')
            if args == ['merge-base', '--is-ancestor', 'aaaa00000000', 'HEAD']:
                return (0, '')
            if args == ['rev-list', '--count', 'aaaa00000000..HEAD']:
                return (0, '4\n')
            if args == ['merge-base', '--is-ancestor', 'bbbb00000000', 'HEAD']:
                return (1, '')
            return (1, '')

        state = freshness.CheckoutState.read(repo, git=fake_git)
        self.assertEqual(state.chain, 'aaaa11112222')
        self.assertEqual(state.head, '111122223333')
        self.assertTrue(state.has_git_history)

        # Current (+dirty stripped)
        cur = state.freshness('aaaa11112222', '111122223333+dirty')
        self.assertEqual(cur.kind, 'current')
        self.assertFalse(cur.is_outdated)
        self.assertEqual(cur.badge, 'Current')

        # Shaders stale
        stale = state.freshness('999988887777', '111122223333')
        self.assertEqual(stale.kind, 'shaders_stale')
        self.assertTrue(stale.is_outdated)
        self.assertTrue(stale.needs_rebuild)
        self.assertEqual(stale.badge, 'Shaders stale')

        # Commits behind
        behind = state.freshness('aaaa11112222', 'aaaa00000000')
        self.assertEqual(behind.kind, 'behind')
        self.assertEqual(behind.commits, 4)
        self.assertTrue(behind.is_outdated)
        self.assertFalse(behind.needs_rebuild)
        self.assertEqual(behind.badge, '4 behind')

        # Other branch takes precedence over stale shaders and is NEVER marked outdated
        other = state.freshness('999988887777', 'bbbb00000000')
        self.assertEqual(other.kind, 'not_in_history')
        self.assertFalse(other.is_outdated)
        self.assertEqual(other.badge, 'Other branch')

        # Unknown when no stamps
        unk = state.freshness(None, None)
        self.assertEqual(unk.kind, 'unknown')
        self.assertFalse(unk.is_outdated)

        # Non-git install without .nxnative-commit: falls back to DMChain and unknown commit
        no_git_state = freshness.CheckoutState.read(repo, git=lambda args: None)
        self.assertFalse(no_git_state.has_git_history)
        self.assertIsNone(no_git_state.head)
        self.assertEqual(no_git_state.freshness('999988887777', 'aaaa00000000').kind, 'shaders_stale')
        self.assertEqual(no_git_state.freshness('aaaa11112222', 'aaaa00000000').kind, 'current')
        self.assertEqual(no_git_state.freshness(None, 'aaaa00000000').kind, 'unknown')

        # Non-git install WITH .nxnative-commit: detects different bundled commit
        (repo / '.nxnative-commit').write_text('cccc33334444\n', encoding='utf-8')
        bundled_state = freshness.CheckoutState.read(repo, git=lambda args: None)
        self.assertFalse(bundled_state.has_git_history)
        self.assertEqual(bundled_state.head, 'cccc33334444')
        diff = bundled_state.freshness('aaaa11112222', 'dddd55556666')
        self.assertEqual(diff.kind, 'different_commit')
        self.assertTrue(diff.is_outdated)
        self.assertEqual(diff.badge, 'Different commit')

        # IPA stamp reading and mtime+size cache hit/invalidation
        ipa = self._make_ipa(self.root / 'game.ipa', chain='aaaa11112222', commit='111122223333')
        self.assertEqual(freshness.read_ipa_stamps(ipa), ('aaaa11112222', '111122223333'))
        with mock.patch.object(freshness.zipfile, 'ZipFile', side_effect=AssertionError('should use cache')):
            self.assertEqual(freshness.read_ipa_stamps(ipa), ('aaaa11112222', '111122223333'))
        # Modify IPA -> cache invalidates and re-reads
        self._make_ipa(ipa, chain='ffff00001111', commit='222233334444')
        st = ipa.stat()
        os.utime(ipa, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        self.assertEqual(freshness.read_ipa_stamps(ipa), ('ffff00001111', '222233334444'))

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_after_pick_restores_options_and_rekeys_on_game_event(self):
        gui, app = self._make_gui_app()
        self.base.touch()
        self.update.touch()
        saved = app.library.remember(library.selection([self.base, self.update], {
            'lang': 'ja', 'bundle_id': 'org.saved.game', 'icon': str(self.root / 'icon.png'),
            'mods_dir': str(self.root / 'mods'), 'split': True,
        }))
        self.assertEqual(saved['id'], '0100000000000000')

        # Pick base + new update NSP in a fresh builder state
        update_v2 = self.root / 'Update [0100000000000800] [v131072].nsp'
        update_v2.touch()
        app._new_game()
        app.files = [str(self.base), str(update_v2)]
        app._after_pick()

        self.assertEqual(app.lang_var.get(), 'ja')
        self.assertEqual(app.bundle_id_var.get(), 'org.saved.game')
        self.assertEqual(app.icon_var.get(), str(self.root / 'icon.png'))
        self.assertEqual(app.mods_var.get(), str(self.root / 'mods'))
        self.assertTrue(app.split)
        self.assertEqual(len(app.library.games), 1)
        self.assertEqual(app.library.games['0100000000000000']['version'], 'v131072')
        self.assertEqual(app.library.games['0100000000000000']['files'], [str(self.base), str(update_v2)])

        # Rekey untagged entry when a build 'game' event supplies authoritative title_id
        nup = self.root / 'Untagged.nup'
        nup.touch()
        untagged = app.library.remember(library.selection([nup], {}))
        old_id = untagged['id']
        app.current = untagged
        app._event({'ev': 'game', 'title_id': '0400AA0011220000', 'name': 'Real Title'})
        self.assertEqual(app.current['id'], '0400AA0011220000')
        self.assertIn('0400AA0011220000', app.library.games)
        self.assertNotIn(old_id, app.library.games)

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_library_freshness_badges_and_rebuild_outdated(self):
        freshness.clear_cache()
        gui, app = self._make_gui_app()

        # Prepare 5 games covering all freshness & Rebuild Outdated edge cases
        f_stale = self.root / 'StaleGame [0100000000001000].nsp'
        f_behind = self.root / 'BehindGame [0100000000002000].nsp'
        f_branch = self.root / 'BranchGame [0100000000003000].nsp'
        f_missing = self.root / 'MissingGame [0100000000004000].nsp'
        f_queued = self.root / 'QueuedGame [0100000000005000].nsp'
        for p in (f_stale, f_behind, f_branch, f_queued):
            p.touch()

        ipa_stale = self._make_ipa(self.root / 'stale.ipa', chain='000000000000', commit='111122223333')
        ipa_behind = self._make_ipa(self.root / 'behind.ipa', chain='aaaa11112222', commit='aaaa00000000')
        ipa_branch = self._make_ipa(self.root / 'branch.ipa', chain='000000000000', commit='bbbb00000000')
        ipa_missing = self._make_ipa(self.root / 'missing.ipa', chain='000000000000', commit='111122223333')
        ipa_queued = self._make_ipa(self.root / 'queued.ipa', chain='000000000000', commit='111122223333')

        for path, ipa in ((f_stale, ipa_stale), (f_behind, ipa_behind), (f_branch, ipa_branch),
                          (f_missing, ipa_missing), (f_queued, ipa_queued)):
            g = app.library.remember(library.selection([path], {}))
            app.library.finish(g, 'Ready', 45, [], str(ipa))
        # Pre-queue QueuedGame so Rebuild Outdated skips it
        app.library.enqueue(app.library.games['0100000000005000'])

        def fake_git(args):
            if args == ['rev-parse', '--short=12', 'HEAD']:
                return (0, '111122223333\n')
            if args == ['merge-base', '--is-ancestor', 'aaaa00000000', 'HEAD']:
                return (0, '')
            if args == ['rev-list', '--count', 'aaaa00000000..HEAD']:
                return (0, '3\n')
            if args == ['merge-base', '--is-ancestor', 'bbbb00000000', 'HEAD']:
                return (1, '')
            return (1, '')

        fake_checkout = freshness.CheckoutState(chain='aaaa11112222', head='111122223333', has_git_history=True, _git=fake_git)
        check_threads = []
        main_tid = threading.get_ident()

        def fake_read(repo_root):
            check_threads.append(threading.get_ident())
            return fake_checkout

        with mock.patch.object(gui.freshness.CheckoutState, 'read', side_effect=fake_read):
            app._browse('Library')
            win = app.browser
            deadline = time.monotonic() + 5
            while len(win.freshness_map) < 5 and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)

            self.assertTrue(check_threads and check_threads[0] != main_tid)
            rows_by_name = {
                win.table.item(iid, 'values')[0]: (win.table.item(iid, 'values')[2], win.table.item(iid, 'tags'))
                for iid in win.table.get_children()
            }
            self.assertEqual(rows_by_name['StaleGame'][0], 'Shaders stale')
            self.assertIn('stale', rows_by_name['StaleGame'][1])
            self.assertEqual(rows_by_name['BehindGame'][0], '3 behind')
            self.assertEqual(rows_by_name['BranchGame'][0], 'Other branch')
            self.assertEqual(rows_by_name['MissingGame'][0], 'Missing files')
            # 4 outdated games (Stale, Behind, Missing, Queued); BranchGame excluded
            self.assertEqual(win.rebuild_btn.cget('text'), 'Rebuild Outdated (4)')

            with mock.patch.object(gui.messagebox, 'showinfo') as showinfo:
                win.rebuild_outdated()
                app.update()
                showinfo.assert_called_once()
                msg = showinfo.call_args[0][1]
                self.assertIn('MissingGame', msg)
                self.assertIn('QueuedGame', msg)

            queued_ids = [q['id'] for q in app.library.queue]
            self.assertIn('0100000000001000', queued_ids)
            self.assertIn('0100000000002000', queued_ids)
            self.assertIn('0100000000005000', queued_ids)
            self.assertNotIn('0100000000003000', queued_ids)  # Other branch excluded
            self.assertNotIn('0100000000004000', queued_ids)  # Missing files excluded
            self.assertIn('Queue', app.browser.title())

    @staticmethod
    def _build_synthetic_xip(cpio_bytes):
        xz = lzma.compress(cpio_bytes, format=lzma.FORMAT_XZ)
        pbzx = b'pbzx' + struct.pack('>Q', 1 << 24) + struct.pack('>QQ', 1 << 24, len(xz)) + xz
        toc_xml = (
            f'<xar><toc><file><name>Content</name><data><offset>0</offset>'
            f'<length>{len(pbzx)}</length><encoding style="application/octet-stream"/></data></file></toc></xar>'
        ).encode('utf-8')
        toc_c = zlib.compress(toc_xml)
        hdr = b'xar!' + struct.pack('>HHQQI', 28, 1, len(toc_c), len(toc_xml), 0)
        return hdr + toc_c + pbzx

    @staticmethod
    def _odc(name, mode, data, ino=1):
        nb = name.encode('utf-8') + b'\0'
        hdr = f'070707000000{ino:06o}{mode:06o}00000000000000000100000000000000000{len(nb):06o}{len(data):011o}'.encode('ascii')
        return hdr + nb + data

    def test_extract_xip_progress_json_and_plain(self):
        sdk = './Xcode.app/Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/'
        cpio = (
            self._odc(sdk + 'iPhoneOS.sdk', 0o040755, b'', ino=1) +
            self._odc(sdk + 'iPhoneOS.sdk/SDKSettings.json', 0o100644, b'{"Version": "26.0"}', ino=2) +
            self._odc(sdk + 'iPhoneOS.sdk/usr/include/a.h', 0o100644, b'int a;', ino=3) +
            self._odc(sdk + 'iPhoneOS.sdk/usr/include/b.h', 0o120755, b'a.h', ino=4) +
            self._odc('TRAILER!!!', 0, b'', ino=0)
        )
        xip = self.root / 'Xcode_26.xip'
        xip.write_bytes(self._build_synthetic_xip(cpio))

        out_json = self.root / 'out_json'
        buf = io.StringIO()
        with mock.patch.object(sys, 'argv', ['extract_xip.py', str(xip), str(out_json), '--progress', 'json']), \
             mock.patch.object(sys, 'stdout', buf):
            extract_xip.main()
        events = [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]
        stages = [e for e in events if e.get('ev') == 'stage']
        stage_ends = [e for e in events if e.get('ev') == 'stage_end']
        progress = [e for e in events if e.get('ev') == 'progress']
        self.assertEqual([s['k'] for s in stages], [1, 2, 3])
        self.assertEqual([s['k'] for s in stage_ends], [1, 2, 3])
        self.assertTrue(all(s['n'] == 3 for s in stages))
        self.assertEqual({p['k'] for p in progress}, {1, 2, 3})
        self.assertEqual((out_json / 'iPhoneOS.sdk/usr/include/b.h').read_bytes(), b'int a;')

        # Default plain mode keeps non-JSON output
        out_plain = self.root / 'out_plain'
        buf_plain = io.StringIO()
        with mock.patch.object(sys, 'argv', ['extract_xip.py', str(xip), str(out_plain)]), \
             mock.patch.object(sys, 'stdout', buf_plain):
            extract_xip.main()
        plain_lines = [line for line in buf_plain.getvalue().splitlines() if line.strip()]
        self.assertTrue(any(line.startswith('xip: Content') for line in plain_lines))
        self.assertFalse(any(line.startswith('{') for line in plain_lines))

    def test_setup_windows_progress_json_and_plain(self):
        rows = [
            dict(name='python module PIL', ok=False, how='pip install pillow'),
            dict(name='LLVM clang (20+)', ok=False, how='https://github.com/llvm/llvm-project/releases'),
            dict(name='iPhoneOS SDK 26+', ok=True, how=''),
        ]
        ok_rows = [dict(r, ok=True) for r in rows]
        ok_proc = subprocess.CompletedProcess([], 0)
        buf = io.StringIO()
        with mock.patch.object(setup_windows.os, 'name', 'nt'), \
             mock.patch.object(setup_windows, 'Path', type(self.root)), \
             mock.patch.object(setup_windows.doctor, 'clear_caches'), \
             mock.patch.object(setup_windows.doctor, 'checks', side_effect=[rows, ok_rows]), \
             mock.patch.object(setup_windows.subprocess, 'run', return_value=ok_proc), \
             mock.patch.object(setup_windows.shutil, 'which', return_value='dotnet'), \
             mock.patch.object(sys, 'argv', ['setup_windows.py', '--apply', '--progress', 'json']), \
             mock.patch.object(sys, 'stdout', buf):
            rc = setup_windows.main()
        self.assertEqual(rc, 0)
        json_events = [json.loads(line) for line in buf.getvalue().splitlines() if line.startswith('{')]
        stages = [e for e in json_events if e.get('ev') == 'stage']
        stage_ends = [e for e in json_events if e.get('ev') == 'stage_end']
        self.assertEqual(len(stages), 4)
        self.assertEqual(len(stage_ends), 4)
        self.assertTrue(all(s.get('indeterminate') is True and s['n'] == 4 for s in stages))
        self.assertEqual([s['k'] for s in stages], [1, 2, 3, 4])

        # Default plain mode emits no JSON events
        buf_plain = io.StringIO()
        with mock.patch.object(setup_windows.os, 'name', 'nt'), \
             mock.patch.object(setup_windows, 'Path', type(self.root)), \
             mock.patch.object(setup_windows.doctor, 'clear_caches'), \
             mock.patch.object(setup_windows.doctor, 'checks', side_effect=[rows, ok_rows]), \
             mock.patch.object(setup_windows.subprocess, 'run', return_value=ok_proc), \
             mock.patch.object(setup_windows.shutil, 'which', return_value='dotnet'), \
             mock.patch.object(sys, 'argv', ['setup_windows.py', '--apply']), \
             mock.patch.object(sys, 'stdout', buf_plain):
            rc = setup_windows.main()
        self.assertEqual(rc, 0)
        self.assertFalse(any(line.startswith('{') for line in buf_plain.getvalue().splitlines()))

    def test_doctor_https_urls(self):
        rows = {r['name']: r for r in doctor.checks()}
        self.assertIn('https://developer.apple.com/download', rows['iPhoneOS SDK 26+']['how'])
        self.assertIn('https://developer.apple.com/download/all/?q=metal%20developer%20tools%20for%20windows',
                      rows['Metal compiler']['how'])
        self.assertIn('https://vulkan.lunarg.com', rows['spirv-cross']['how'])
        self.assertIn('https://github.com/facebook/zstd/releases', rows['zstd']['how'])

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_maintenance_progress_cancel_and_close(self):
        gui, app = self._make_gui_app()
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        seen_kwargs = []

        def fake_popen(cmd, **kwargs):
            seen_kwargs.append(kwargs)
            proc = mock.MagicMock()
            proc.pid = 4242
            proc.poll.return_value = None
            proc.__enter__.return_value = proc
            proc.__exit__.return_value = False
            def lines():
                yield json.dumps(dict(ev='stage', k=1, n=3, name='Scanning Xcode.xip')) + '\n'
                yield json.dumps(dict(ev='progress', k=1, frac=0.5, done=512, total=1024, unit='B')) + '\n'
                started.set()
                release.wait(5)
            proc.stdout = lines()
            proc.wait.return_value = -15
            return proc

        with mock.patch.object(gui.subprocess, 'Popen', side_effect=fake_popen):
            app._maintenance(['python', 'extract_xip.py', 'Xcode.xip', '--progress', 'json'],
                             label='Extracting Xcode.xip…', kind='xip')
            self.assertTrue(app.maintenance)
            self.assertEqual(app.btn.state, 'indeterminate')
            self.assertTrue(app.cancel.winfo_manager())
            self.assertTrue(started.wait(2))
            deadline = time.monotonic() + 3
            while app.btn.state != 'running' and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertIsNotNone(app.maint_proc)
            self.assertEqual(app.btn.state, 'running')
            self.assertGreater(app.btn.frac, 0.0)
            if os.name == 'nt':
                self.assertIn('creationflags', seen_kwargs[0])
            else:
                self.assertTrue(seen_kwargs[0].get('start_new_session'))

            # _close asks confirmation and respects False
            with mock.patch.object(gui.messagebox, 'askyesno', return_value=False) as ask:
                app._close()
                ask.assert_called_once_with('Setup running', 'Stop setup and close?')
                self.assertTrue(app.winfo_exists())
                self.assertFalse(app.maint_cancelled)

            # Cancelling tolerates OSError from killpg/taskkill and still resets UI
            with mock.patch.object(gui.subprocess, 'run', side_effect=OSError('gone')), \
                 mock.patch.object(os, 'getpgid', side_effect=OSError('gone'), create=True), \
                 mock.patch.object(os, 'killpg', side_effect=OSError('gone'), create=True):
                app._cancel()
            self.assertTrue(app.maint_cancelled)
            release.set()
            deadline = time.monotonic() + 5
            while app.maintenance and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertFalse(app.maintenance)
            self.assertIsNone(app.maint_proc)
            self.assertFalse(app.maint_cancelled)
            self.assertFalse(app.cancel.winfo_manager())
            self.assertIn(app.btn.state, ('ready', 'disabled'))
            log_text = app.log.get('1.0', 'end')
            self.assertIn('Setup cancelled.', log_text)
            self.assertIn('win/sdk/out', log_text)

        # _close with askyesno=True cancels active maintenance and destroys the window
        app.maintenance = True
        app.maint_proc = mock.MagicMock()
        app.maint_proc.poll.return_value = None
        with mock.patch.object(gui.messagebox, 'askyesno', return_value=True) as ask, \
             mock.patch.object(app, '_terminate_process') as term:
            app._close()
            ask.assert_called_once_with('Setup running', 'Stop setup and close?')
            term.assert_called_once()
            with self.assertRaises(gui.tk.TclError):
                app.winfo_exists()

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_doctor_clickable_links_and_settings_persistence(self):
        gui, app = self._make_gui_app()
        app.doctor_results = [
            dict(name='iPhoneOS SDK 26+', ok=False, required=True, detail='not found',
                 how='python win/sdk/extract_xip.py <Xcode_26.xip> (Xcode from https://developer.apple.com/download, free Apple ID)'),
            dict(name='Metal compiler (iphoneos)', ok=False, required=True, detail='not found',
                 how='Metal Developer Tools for Windows: https://developer.apple.com/download/all/?q=metal%20developer%20tools%20for%20windows (Apple ID)'),
        ]
        app._open_doctor()
        app.update()

        # Startup update toggle must NOT live in Toolchain Check anymore
        checkbuttons = [w for w in app._doctor_win.winfo_children() if w.winfo_class() == 'Checkbutton']
        self.assertEqual(checkbuttons, [])

        # Structured doctor cards expose clickable Download controls that open webbrowser
        def find_downloads(w):
            found = []
            if isinstance(w, (gui.Ghost, gui.Link)) and getattr(w, 'text', '') == 'Download':
                found.append(w)
            elif isinstance(w, gui.Link) and w.cget('text') == 'Download':
                found.append(w)
            for ch in w.winfo_children():
                found.extend(find_downloads(ch))
            return found

        dl_controls = find_downloads(app._doctor_list)
        self.assertEqual(len(dl_controls), 2)
        opened = []
        with mock.patch.object(gui.webbrowser, 'open', side_effect=opened.append):
            for ctrl in dl_controls:
                ctrl.command()
        self.assertEqual(opened, [
            'https://developer.apple.com/download',
            'https://developer.apple.com/download/all/?q=metal%20developer%20tools%20for%20windows',
        ])
        app._doctor_win.destroy()

        # Settings dialog toggles and persists check_updates
        self.assertFalse(app.s.get('check_updates', True))
        win = app._open_settings()
        app.update()
        win._check_updates_cb.invoke()
        app.update()
        self.assertTrue(app.s['check_updates'])
        saved = json.loads(gui.SETTINGS.read_text(encoding='utf-8'))
        self.assertTrue(saved['check_updates'])
        win._check_updates_cb.invoke()
        app.update()
        self.assertFalse(app.s['check_updates'])
        saved = json.loads(gui.SETTINGS.read_text(encoding='utf-8'))
        self.assertFalse(saved['check_updates'])
        win.destroy()


    def test_gui_truncate_helpers(self):
        spec = importlib.util.spec_from_loader('gui_trunc', SourceFileLoader('gui_trunc', str(WIN / 'gui.pyw')))
        assert spec is not None and spec.loader is not None
        gui: Any = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gui)
        measure = lambda s: len(s) * 8
        self.assertEqual(gui.truncate_end('short', 100, measure), 'short')
        t_end = gui.truncate_end('Rewriting game code · translating shaders', 120, measure)
        self.assertTrue(t_end.endswith('…'))
        self.assertLessEqual(measure(t_end), 120)
        self.assertEqual(gui.truncate_end('abc', 0, measure), '')

        long_path = r'C:\Users\Developer\Documents\SwitchBackups\VeryLongFolderName\AnotherNestedDirectory\MyGame_v1.0.ipa'
        self.assertEqual(gui.truncate_middle('short.ipa', 200, measure), 'short.ipa')
        t_mid = gui.truncate_middle(long_path, 200, measure)
        self.assertIn('…', t_mid)
        self.assertTrue(t_mid.startswith('C:\\'))
        self.assertTrue(t_mid.endswith('.ipa'))
        self.assertLessEqual(measure(t_mid), 200)
        multi = gui.truncate_middle(long_path + '\n' + long_path + '-data', 200, measure)
        self.assertEqual(len(multi.splitlines()), 2)
        for line in multi.splitlines():
            self.assertLessEqual(measure(line), 200)

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_responsive_layout_640x480_and_dpi_scaling(self):
        gui, app = self._make_gui_app()
        app.deiconify()
        app.geometry('640x480')
        deep = self.root / ('a' * 40) / ('b' * 40) / ('c' * 40) / ('d' * 40)
        deep.mkdir(parents=True)
        game_file = deep / 'VeryLongGameTitle [010015100B514000].nsp'
        game_file.write_bytes(b'game')
        keys_file = deep / 'prod.keys'
        keys_file.write_text('key=0\n')
        mods_dir = deep / 'mods'
        (mods_dir / 'HDTexturePackAnd60FPSPatch' / 'romfs').mkdir(parents=True)
        out_path = deep / 'SuperLongOutputPackageName_iOS_Release.ipa'
        self.assertGreaterEqual(len(str(out_path)), 180)

        app.files = [str(game_file)]
        app.keys = str(keys_file)
        app.out = str(out_path)
        app.mods_var.set(str(mods_dir))
        app._toggle_adv()
        app._refresh()

        gui.set_responsive_text(app.res_path, str(out_path))
        gui.set_responsive_text(app.res_hint, 'Sign and install it with Sideloadly.')
        app.result.pack(fill='x', pady=(14, 0))

        gui.set_responsive_text(app.cap_path, str(deep / 'SuperLongGameName-capture.ipa'))
        gui.set_responsive_text(
            app.cap_hint,
            f'1) Sideload the capture IPA and run.\n2) Copy "On My iPhone > Game > gl_capture" to {deep}.\n3) Build again.',
        )
        app.cap_card.pack(fill='x', pady=(14, 0))
        app._fit_all()
        for _ in range(5):
            app.update()
            time.sleep(.01)

        # Output row: out_lbl truncated, Change / Reset / Advanced options inside card
        out_frame = app.out_lbl.master
        self.assertIn('…', app.out_lbl.cget('text'))
        for ctrl in (app.out_lbl, app.out_link, app.out_reset, app.adv_link):
            self.assertGreater(ctrl.winfo_width(), 0)
            self.assertLessEqual(ctrl.winfo_rootx() + ctrl.winfo_width(), out_frame.winfo_rootx() + out_frame.winfo_width() + 2)

        # prod.keys checkmark visible inside card
        self.assertIsNotNone(app.key_check)
        key_body = app.key_check.master
        self.assertIn('…', app.key_lbl.cget('text'))
        self.assertLessEqual(app.key_check.winfo_rootx() + app.key_check.winfo_width(), key_body.winfo_rootx() + key_body.winfo_width() + 2)

        # Result & capture cards: Ghost buttons visible inside card bounds
        for btn in (app.res_btn, app.cap_btn):
            body = btn.master
            self.assertGreater(btn.winfo_width(), 0)
            self.assertLessEqual(btn.winfo_rootx() + btn.winfo_width(), body.winfo_rootx() + body.winfo_width() + 2)

        # Choice tiles wrap within tile body width (not hardcoded 290)
        for tile in (*app.tiles, *app.iml_tiles):
            wl = int(tile.sub_lbl.cget('wraplength'))
            self.assertGreater(wl, 0)
            self.assertLessEqual(wl, tile.body.winfo_width())

        # mods_lbl has dynamic wraplength within advanced panel
        mods_wl = int(app.mods_lbl.cget('wraplength'))
        self.assertGreater(mods_wl, 0)
        self.assertLessEqual(mods_wl, app.adv.winfo_width())

        # DPI scaling (125% and 150%): Ghost, pill, and BuildButton text never clip or collide
        for scale in (1.6667, 2.0):
            app.tk.call('tk', 'scaling', scale)
            g = gui.Ghost(app.c2.body, 'Show capture IPA in folder', lambda: None)
            self.assertGreaterEqual(int(g['width']), g._font.measure(g.text) + 20)
            self.assertGreaterEqual(int(g['height']), g._font.metrics('linespace') + 10)
            g.destroy()

            app._pill('3 tools missing', gui.BAD)
            self.assertGreaterEqual(int(app.pill['width']), app._pill_font.measure('3 tools missing') + 30)
            self.assertGreaterEqual(int(app.pill['height']), app._pill_font.metrics('linespace') + 10)

            app.btn.set('running', 'Rewriting game code  ·  translating very long shader pipeline stage name      2/5', 0.67)
            app.update()
            lbl_bbox = app.btn.bbox('label')
            pct_bbox = app.btn.bbox('pct')
            self.assertIsNotNone(lbl_bbox)
            self.assertIsNotNone(pct_bbox)
            self.assertLess(lbl_bbox[2], pct_bbox[0], f'BuildButton label collided with pct at scale {scale}')

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_secondary_dialogs_scrollbars_empty_state_and_escape(self):
        gui, app = self._make_gui_app()

        # _cache: scrollbar, empty state when no cache groups exist, and Escape closes dialog
        with mock.patch.object(gui.library, 'cache_groups', return_value=[]):
            win = app._cache()
            deadline = time.monotonic() + 5
            listbox = next(w for w in win.winfo_children() if w.winfo_class() == 'Listbox')
            scrollbars = [w for w in win.winfo_children() if w.winfo_class() == 'TScrollbar']
            self.assertEqual(len(scrollbars), 1)
            empty_lbls = [w for w in listbox.winfo_children() if w.winfo_class() == 'Label']
            self.assertEqual(len(empty_lbls), 1)
            while not empty_lbls[0].winfo_ismapped() and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertTrue(empty_lbls[0].winfo_ismapped())
            self.assertIn('No cached', empty_lbls[0].cget('text'))
            self.assertEqual(win.cget('bg'), gui.BG)
            self.assertEqual(win.minsize(), (480, 320))
            self.assertTrue(win.bind('<Escape>'))
            win.focus_force()
            app.update()
            win.event_generate('<Escape>')
            app.update()
            self.assertFalse(win.winfo_exists())

        # _catalog: themed bg, explicit geometry/minsize, vertical scrollbar, and Escape closes dialog
        tid = '010015100B514000'
        sample = self.root / f'Game [{tid}].nsp'
        sample.write_bytes(b'game')
        app.files = [str(sample)]
        cat_path = gui.REPO / 'dm/games' / tid / 'achievements.tsv'
        if not cat_path.is_file():
            # Fall back to any bundled catalog if that title ID is absent
            cat_path = next((gui.REPO / 'dm/games').glob('*/achievements.tsv'))
            tid = cat_path.parent.name
            sample = self.root / f'Game [{tid}].nsp'
            sample.write_bytes(b'game')
            app.files = [str(sample)]
        cwin = app._catalog()
        self.assertIsNotNone(cwin)
        app.update()
        self.assertEqual(cwin.cget('bg'), gui.BG)
        self.assertEqual(cwin.minsize(), (420, 300))
        self.assertTrue(cwin.bind('<Escape>'))
        all_desc = []
        def walk(w):
            for c in w.winfo_children():
                all_desc.append(c)
                walk(c)
        walk(cwin)
        self.assertTrue(any(w.winfo_class() == 'Text' for w in all_desc))
        self.assertTrue(any(w.winfo_class() == 'TScrollbar' for w in all_desc))
        cwin.focus_force()
        app.update()
        cwin.event_generate('<Escape>')
        app.update()
        self.assertFalse(cwin.winfo_exists())


class PersistentToolchainAndUpdater(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def _make_sdk(self, parent, name='iPhoneOS26.1.sdk', ver='26.1'):
        sdk = parent / name
        sdk.mkdir(parents=True, exist_ok=True)
        (sdk / 'SDKSettings.json').write_text(json.dumps({'Version': ver}), encoding='utf-8')
        return sdk

    def _make_release_zip(self, path, tag, extra_files=None, version_override=None, top_folder=None):
        stem = top_folder if top_folder is not None else f'NXNative-{tag}'
        prefix = (stem + '/') if stem else ''
        with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(prefix + 'Build-IPA-GUI.bat', '@echo off\n')
            zf.writestr(prefix + 'win/gui.pyw', '# gui\n')
            if version_override is not False:
                zf.writestr(prefix + 'win/VERSION', (version_override if version_override is not None else tag) + '\n')
            for rel, data in (extra_files or {}).items():
                zf.writestr(prefix + rel, data)
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def test_persistent_config_and_sdk_fallback(self):
        import doctor
        import toolchain as tc

        local_app = self.root / 'localappdata'
        fake_win = self.root / 'repo/win'
        legacy_cfg = fake_win / 'toolchain.json'
        legacy_sdk = self._make_sdk(fake_win / 'sdk/out', 'iPhoneOS26.0.sdk', '26.0')
        legacy_cfg.parent.mkdir(parents=True, exist_ok=True)
        legacy_cfg.write_text(json.dumps({'llvm': str(self.root / 'legacy_llvm'), 'zstd_dir': str(self.root / 'legacy_zstd')}), encoding='utf-8')

        env = {'LOCALAPPDATA': str(local_app)}
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(tc, 'WIN', fake_win), \
             mock.patch.object(tc, 'CONFIG', legacy_cfg):
            for k in ('NXW_IOS_SDK', 'NXW_LLVM', 'NXW_ZSTD_DIR'):
                os.environ.pop(k, None)
            tc.clear_caches()
            # Falls back to legacy win/toolchain.json and win/sdk/out
            self.assertEqual(tc.setting('llvm'), str(self.root / 'legacy_llvm'))
            self.assertEqual(tc.ios_sdk(), legacy_sdk)
            # doctor detects the legacy SDK without manual migration
            rows = {r['name']: r for r in doctor.checks()}
            self.assertTrue(rows['iPhoneOS SDK 26+']['ok'])

            # Persistent %LOCALAPPDATA%\NXNative\sdk takes precedence over legacy win/sdk/out
            persistent_sdk = self._make_sdk(local_app / 'NXNative/sdk', 'iPhoneOS27.0.sdk', '27.0')
            tc.clear_caches()
            self.assertEqual(tc.ios_sdk(), persistent_sdk)

            # Persistent %LOCALAPPDATA%\NXNative\toolchain.json overrides legacy key while keeping unoverridden legacy keys
            saved = tc.save_user_config({'llvm': str(self.root / 'new_llvm')})
            self.assertEqual(saved, local_app / 'NXNative/toolchain.json')
            self.assertEqual(tc.setting('llvm'), str(self.root / 'new_llvm'))
            self.assertEqual(tc.setting('zstd_dir'), str(self.root / 'legacy_zstd'))

    def test_extract_xip_defaults_to_localappdata_and_toolchain_resolves_it(self):
        import lzma, struct, zlib
        sys.path.insert(0, str(WIN / 'sdk'))
        import extract_xip
        import toolchain as tc

        def odc(name, mode, data=b'', ino=1):
            n = name.encode() + b'\0'
            h = (b'070707' + b'%06o' % 0 + b'%06o' % ino + b'%06o' % mode + b'%06o' % 0 * 2 +
                 b'%06o' % 1 + b'%06o' % 0 + b'%011o' % 0 + b'%06o' % len(n) + b'%011o' % len(data))
            return h + n + data

        sdk_prefix = './Xcode.app/Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/'
        cpio = (odc(sdk_prefix + 'iPhoneOS.sdk', 0o040755) +
                odc(sdk_prefix + 'iPhoneOS.sdk/SDKSettings.json', 0o100644, b'{"Version": "26.2"}', ino=2) +
                odc('TRAILER!!!', 0))
        c = lzma.compress(cpio, format=lzma.FORMAT_XZ)
        body = b'pbzx' + struct.pack('>Q', 1 << 24) + struct.pack('>QQ', 1 << 24, len(c)) + c
        toc = (f'<?xml version="1.0"?><xar><toc><file id="1"><name>Content</name><data><offset>0</offset>'
               f'<length>{len(body)}</length><encoding style="application/octet-stream"/></data></file></toc></xar>').encode()
        tc_z = zlib.compress(toc)
        xip = self.root / 'Xcode_26.xip'
        xip.write_bytes(b'xar!' + struct.pack('>HHQQI', 28, 1, len(tc_z), len(toc), 0) + tc_z + body)

        local_app = self.root / 'localappdata'
        fake_win = self.root / 'empty_repo/win'
        with mock.patch.dict(os.environ, {'LOCALAPPDATA': str(local_app)}, clear=False), \
             mock.patch.object(sys, 'argv', ['extract_xip.py', str(xip)]), \
             mock.patch.object(tc, 'WIN', fake_win), \
             mock.patch.object(tc, 'CONFIG', fake_win / 'toolchain.json'):
            os.environ.pop('NXW_IOS_SDK', None)
            extract_xip.main()
            tc.clear_caches()
            expected = local_app / 'NXNative/sdk/iPhoneOS.sdk'
            self.assertTrue((expected / 'SDKSettings.json').is_file())
            self.assertEqual(tc.ios_sdk(), expected)

    def test_release_resolution_https_enforcement_and_git_readonly_fallback(self):
        # 1. Packaged writable install resolves ZIP and .sha256 assets over HTTPS
        install = self.root / 'packaged'
        (install / 'win').mkdir(parents=True)
        (install / 'win/VERSION').write_text('win-v2.9.0\n', encoding='ascii')
        releases = [{
            'tag_name': 'win-v2.10.0',
            'assets': [
                {'name': 'NXNative-win-v2.10.0.zip', 'size': 1234,
                 'browser_download_url': 'https://github.com/chillsam0/NXNative-Windows/releases/download/win-v2.10.0/NXNative-win-v2.10.0.zip'},
                {'name': 'NXNative-win-v2.10.0.zip.sha256', 'size': 80,
                 'browser_download_url': 'https://github.com/chillsam0/NXNative-Windows/releases/download/win-v2.10.0/NXNative-win-v2.10.0.zip.sha256'},
            ],
        }]
        with mock.patch.object(updates, 'fetch', return_value=releases):
            info = updates.check_detailed(install)
        self.assertTrue(info.update_available)
        self.assertTrue(info.can_self_update)
        self.assertTrue(info.zip_url.startswith('https://'))
        self.assertTrue(info.sha256_url.startswith('https://'))

        # 2. HTTP or untrusted host is rejected
        self.assertFalse(updates.is_allowed_url('http://github.com/chillsam0/NXNative-Windows/releases/download/win-v2.10.0/a.zip'))
        self.assertFalse(updates.is_allowed_url('https://evil.example.com/a.zip'))
        with self.assertRaises(updates.UpdateError):
            updates.validate_https_url('http://api.github.com/repos/chillsam0/NXNative-Windows/releases')

        # 3. Git checkout falls back to browser URL
        git_install = self.root / 'git_checkout'
        (git_install / '.git').mkdir(parents=True)
        ok, reason = updates.can_replace_in_place(git_install)
        self.assertFalse(ok)
        self.assertIn('Git checkout', reason)
        with mock.patch.object(updates, 'installed', return_value='a' * 40), \
             mock.patch.object(updates, 'fetch', return_value={'ahead_by': 3}):
            ginfo = updates.check_detailed(git_install)
        self.assertTrue(ginfo.update_available)
        self.assertFalse(ginfo.can_self_update)
        self.assertIn('/compare/', ginfo.web_url)

        # 4. Read-only folder falls back to browser URL
        with mock.patch.object(updates, '_dir_writable', return_value=False), \
             mock.patch.object(updates, 'fetch', return_value=releases):
            rinfo = updates.check_detailed(install)
        self.assertTrue(rinfo.update_available)
        self.assertFalse(rinfo.can_self_update)
        self.assertIn('not writable', rinfo.self_update_reason)

    def test_download_and_verify_sha256_success_and_failure_cleanup(self):
        tag = 'win-v2.10.0'
        src_zip = self.root / f'src-NXNative-{tag}.zip'
        good_digest = self._make_release_zip(src_zip, tag)
        work = self.root / 'work'
        info = updates.UpdateInfo(
            kind='release', installed='win-v2.9.0', latest=tag, update_available=True,
            message='update', web_url='https://github.com/chillsam0/NXNative-Windows/releases/tag/' + tag,
            zip_url=f'https://github.com/chillsam0/NXNative-Windows/releases/download/{tag}/NXNative-{tag}.zip',
            zip_name=f'NXNative-{tag}.zip', zip_size=src_zip.stat().st_size,
            sha256_url=f'https://github.com/chillsam0/NXNative-Windows/releases/download/{tag}/NXNative-{tag}.zip.sha256',
            sha256_name=f'NXNative-{tag}.zip.sha256', can_self_update=True,
        )

        # Mismatched SHA-256 deletes temporary archive and raises UpdateError
        def fake_dl_bad(url, dest, progress=None, timeout=60, expected_size=None):
            dest = Path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if url.endswith('.sha256'):
                dest.write_text(f'{"0" * 64}  NXNative-{tag}.zip\n', encoding='ascii')
            else:
                shutil.copy2(src_zip, dest)
                if progress: progress(src_zip.stat().st_size, src_zip.stat().st_size)
            return dest

        with mock.patch.object(updates, 'download_file', side_effect=fake_dl_bad):
            with self.assertRaises(updates.UpdateError) as ctx:
                updates.download_and_verify(info, work)
        self.assertIn('checksum mismatch', str(ctx.exception).lower())
        self.assertFalse((work / f'NXNative-{tag}.zip').exists())
        self.assertFalse((work / f'NXNative-{tag}.zip.sha256').exists())

        # Matching SHA-256 succeeds and reports progress
        seen_progress = []
        def fake_dl_good(url, dest, progress=None, timeout=60, expected_size=None):
            dest = Path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if url.endswith('.sha256'):
                dest.write_text(f'{good_digest}  NXNative-{tag}.zip\n', encoding='ascii')
            else:
                shutil.copy2(src_zip, dest)
                if progress: progress(src_zip.stat().st_size, src_zip.stat().st_size)
            return dest

        with mock.patch.object(updates, 'download_file', side_effect=fake_dl_good):
            verified = updates.download_and_verify(info, work, progress=lambda d, t: seen_progress.append((d, t)))
        self.assertTrue(verified.is_file())
        self.assertTrue(seen_progress)

    def test_stage_archive_validation_and_zip_slip_rejection(self):
        install = self.root / 'install'
        install.mkdir()
        # 1. Valid archive stages cleanly
        good_zip = self.root / 'good.zip'
        self._make_release_zip(good_zip, 'win-v2.10.0')
        staged = updates.stage_archive(good_zip, 'win-v2.10.0', install_root=install)
        self.assertEqual(staged.parent, install.parent)
        self.assertEqual((staged / 'win/VERSION').read_text(encoding='ascii').strip(), 'win-v2.10.0')
        shutil.rmtree(staged)

        # 2. Mismatched win/VERSION is rejected and staging dir cleaned up
        bad_ver_zip = self.root / 'badver.zip'
        self._make_release_zip(bad_ver_zip, 'win-v2.10.0', version_override='win-v2.9.9')
        before = set(self.root.iterdir())
        with self.assertRaises(updates.UpdateError):
            updates.stage_archive(bad_ver_zip, 'win-v2.10.0', install_root=install)
        self.assertEqual(set(self.root.iterdir()), before)

        # 3. Path traversal member is rejected
        slip_zip = self.root / 'slip.zip'
        self._make_release_zip(slip_zip, 'win-v2.10.0', extra_files={'../../escaped.txt': 'nope'})
        with self.assertRaises(updates.UpdateError):
            updates.stage_archive(slip_zip, 'win-v2.10.0', install_root=install)

    def test_migrate_user_files_and_apply_swap_and_rollback(self):
        install = self.root / 'NXNative'
        (install / 'win').mkdir(parents=True)
        (install / 'win/VERSION').write_text('win-v2.9.0\n', encoding='ascii')
        (install / 'Build-IPA-GUI.bat').write_text('@echo old\n', encoding='ascii')
        legacy_sdk = self._make_sdk(install / 'win/sdk/out', 'iPhoneOS26.1.sdk', '26.1')
        (install / 'win/toolchain.json').write_text(json.dumps({'ios_sdk': str(legacy_sdk), 'llvm': 'C:\\LLVM'}), encoding='utf-8')
        (install / 'win/gui_settings.json').write_text(json.dumps({'keys': 'k'}), encoding='utf-8')

        state = self.root / 'localappdata/NXNative'
        updates.migrate_user_files(install, state_dir=state)
        migrated_sdk = state / 'sdk/iPhoneOS26.1.sdk'
        self.assertTrue((migrated_sdk / 'SDKSettings.json').is_file())
        cfg = json.loads((state / 'toolchain.json').read_text(encoding='utf-8'))
        self.assertEqual(cfg['ios_sdk'], str(migrated_sdk.resolve()))
        self.assertEqual(cfg['llvm'], 'C:\\LLVM')
        self.assertTrue((state / 'settings.json').is_file())

        # Successful swap replaces install with staged release
        new_zip = self.root / 'new.zip'
        self._make_release_zip(new_zip, 'win-v2.10.0')
        staged = updates.stage_archive(new_zip, 'win-v2.10.0', install_root=install)
        updates.apply_swap(target=install, staged=staged, relaunch=False, retry_timeout=0.05)
        self.assertEqual((install / 'win/VERSION').read_text(encoding='ascii').strip(), 'win-v2.10.0')
        self.assertFalse(staged.exists())

        # Rollback on failure when moving staged -> target (e.g. locked file) restores backup and logs error
        staged2 = updates.stage_archive(new_zip, 'win-v2.10.0', install_root=install)
        (install / 'win/VERSION').write_text('win-v2.10.0\n', encoding='ascii')
        (staged2 / 'win/VERSION').write_text('win-v2.11.0\n', encoding='ascii')
        err_log = self.root / 'swap-error.log'
        real_rename = os.rename
        calls = [0]
        def flaky_rename(src, dst):
            calls[0] += 1
            if calls[0] == 2:  # fail moving staged -> target
                raise PermissionError('file is locked')
            return real_rename(src, dst)
        with mock.patch.object(os, 'rename', side_effect=flaky_rename), \
             mock.patch.object(updates, '_show_error_dialog') as show_dialog:
            with self.assertRaises(updates.UpdateError) as ctx:
                updates.apply_swap(target=install, staged=staged2, relaunch=False, retry_timeout=0.0, error_log=err_log)
        show_dialog.assert_called_once()
        self.assertIn('restored', str(ctx.exception))
        self.assertEqual((install / 'win/VERSION').read_text(encoding='ascii').strip(), 'win-v2.10.0')
        self.assertTrue(err_log.is_file())
        self.assertIn('file is locked', err_log.read_text(encoding='utf-8'))

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_toolchain_path_picker_and_update_guards(self):
        import doctor
        import toolchain as tc

        spec = importlib.util.spec_from_loader('gui_upd_test', SourceFileLoader('gui_upd_test', str(WIN / 'gui.pyw')))
        assert spec is not None and spec.loader is not None
        gui: Any = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gui)
        gui.STATE, gui.SETTINGS = self.root / 'state', self.root / 'state/settings.json'
        library.save(gui.SETTINGS, {'check_updates': False})
        gui.App._doctor = lambda app: None
        gui.enable_file_drop = lambda *a: None
        app = gui.App()
        self.addCleanup(lambda: app.winfo_exists() and app.destroy())
        app.withdraw()

        # 1. Toolchain dialog saves ios_sdk to %LOCALAPPDATA%\NXNative\toolchain.json and doctor detects it
        local_app = self.root / 'localappdata'
        custom_sdk = self._make_sdk(self.root / 'custom_sdks', 'iPhoneOS26.4.sdk', '26.4')
        with mock.patch.dict(os.environ, {'LOCALAPPDATA': str(local_app)}, clear=False):
            os.environ.pop('NXW_IOS_SDK', None)
            tc.clear_caches()
            app._open_doctor()
            app._doctor_path_vars['ios_sdk'].set(str(custom_sdk))
            app._doctor_save_paths()
            app.update()
            self.assertEqual(tc.ios_sdk(), custom_sdk)
            rows = {r['name']: r for r in doctor.checks()}
            self.assertTrue(rows['iPhoneOS SDK 26+']['ok'])
            self.assertIn(str(custom_sdk), rows['iPhoneOS SDK 26+']['detail'])
            if app._doctor_win and app._doctor_win.winfo_exists():
                app._doctor_win.destroy()

        # 2. Update blocks when a build/queue/maintenance task is active
        self_upd_info = updates.UpdateInfo(
            kind='release', installed='win-v2.9.0', latest='win-v2.10.0', update_available=True,
            message='win-v2.10.0 is available. You have win-v2.9.0.',
            web_url='https://github.com/chillsam0/NXNative-Windows/releases/tag/win-v2.10.0',
            zip_url='https://github.com/chillsam0/NXNative-Windows/releases/download/win-v2.10.0/NXNative-win-v2.10.0.zip',
            zip_name='NXNative-win-v2.10.0.zip',
            sha256_url='https://github.com/chillsam0/NXNative-Windows/releases/download/win-v2.10.0/NXNative-win-v2.10.0.zip.sha256',
            sha256_name='NXNative-win-v2.10.0.zip.sha256',
            can_self_update=True,
        )
        app.maintenance = True
        with mock.patch.object(gui.messagebox, 'showinfo') as showinfo, \
             mock.patch.object(gui.messagebox, 'askyesno') as askyesno:
            app._update_result(False, self_upd_info)
            showinfo.assert_called_once()
            self.assertIn('Wait until', showinfo.call_args[0][1])
            askyesno.assert_not_called()
        app.maintenance = False

        # 3. Git checkout falls back to opening the browser URL
        git_info = updates.UpdateInfo(
            kind='git', installed='a' * 40, latest='main', update_available=True,
            message='The fork has 2 new commit(s).',
            web_url='https://github.com/chillsam0/NXNative-Windows/compare/' + 'a' * 40 + '...main',
            can_self_update=False,
            self_update_reason='This installation is a Git checkout.',
        )
        with mock.patch.object(gui.messagebox, 'askyesno', return_value=True) as askyesno, \
             mock.patch('webbrowser.open') as wb_open:
            app._update_result(False, git_info)
            self.assertIn('Git checkout', askyesno.call_args[0][1])
            wb_open.assert_called_once_with(git_info.web_url)

    def test_launch_swap_helper_subprocess_replaces_install_and_cleans_up(self):
        install = self.root / 'NXNative-app'
        (install / 'win').mkdir(parents=True)
        (install / 'win/VERSION').write_text('win-v2.9.0\n', encoding='ascii')
        (install / 'Build-IPA-GUI.bat').write_text('@echo old\n', encoding='ascii')

        work = self.root / 'dl-work'
        work.mkdir()
        zip_path = work / 'NXNative-win-v2.10.0.zip'
        self._make_release_zip(zip_path, 'win-v2.10.0')
        staged = updates.stage_archive(zip_path, 'win-v2.10.0', install_root=install)

        proc = updates.launch_swap_helper(
            target=install,
            staged=staged,
            pid=0,
            relaunch=False,
            cleanup_paths=[work],
        )
        self.assertEqual(proc.wait(timeout=15), 0)
        self.assertEqual((install / 'win/VERSION').read_text(encoding='ascii').strip(), 'win-v2.10.0')
        self.assertFalse(staged.exists())
        self.assertFalse(work.exists())
        self.assertEqual(list(self.root.glob('.nxnative-swap-*.py')), [])



