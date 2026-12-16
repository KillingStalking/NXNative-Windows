"""Library, GUI queue, setup and release checks. No game data, keys or network required."""
import hashlib
import importlib.util
from importlib.machinery import SourceFileLoader
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import zipfile

WIN = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(WIN), str(WIN.parent / 'scripts')]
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
            self.assertTrue(updates.check()[1].endswith('/win-v2.10.0'))
        with mock.patch.object(updates, 'installed', return_value='a' * 40), mock.patch.object(updates, 'fetch', return_value={'ahead_by': 0}):
            self.assertEqual(updates.check()[1], '')

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_queue_survives_failure_and_pauses_on_cancel(self):
        spec = importlib.util.spec_from_loader('gui_test', SourceFileLoader('gui_test', str(WIN / 'gui.pyw')))
        gui = importlib.util.module_from_spec(spec)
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
                app._cancel()
            release.set()
            while len(app.library.history) < 3 and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertFalse(app.running_queue)
            self.assertEqual(app.library.history[0]['status'], 'Cancelled')
            self.assertEqual(app.library.queue, jobs[3:])

    def _make_gui_app(self):
        spec = importlib.util.spec_from_loader('gui_test', SourceFileLoader('gui_test', str(WIN / 'gui.pyw')))
        gui = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gui)
        gui.STATE, gui.SETTINGS = self.root, self.root / 'settings.json'
        library.save(gui.SETTINGS, {'check_updates': False})
        gui.App._doctor = lambda app: None
        gui.enable_file_drop = lambda *a: None
        app = gui.App()
        self.addCleanup(lambda: app.winfo_exists() and app.destroy())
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
            app._cancel()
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

    def test_doctor_checks_manual_flags(self):
        import doctor
        rows = doctor.checks()
        by_name = {r['name']: r for r in rows}
        manual_expected = {'iPhoneOS SDK 26+', 'Metal compiler (iphoneos)', 'Metal compiler (macosx)'}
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
        def run_setup(post_stdout, post_rc=0, plan_cmds=(), cmd_rc=0, prepare_rc=0, has_dotnet=True):
            calls = []
            def fake_run(cmd, **kwargs):
                calls.append(cmd)
                if len(cmd) >= 3 and str(cmd[1]).endswith('doctor.py') and '--json' in cmd:
                    return subprocess.CompletedProcess(cmd, post_rc, stdout=post_stdout, stderr='')
                if len(cmd) >= 3 and '--prepare-tools' in cmd:
                    return subprocess.CompletedProcess(cmd, prepare_rc)
                return subprocess.CompletedProcess(cmd, cmd_rc)
            out = []
            with mock.patch.object(os, 'name', 'nt'), \
                 mock.patch.object(sys, 'argv', ['setup_windows.py', '--apply']), \
                 mock.patch.object(setup_windows.doctor, 'checks', return_value=[]), \
                 mock.patch.object(setup_windows, 'plan', return_value=iter(plan_cmds)), \
                 mock.patch.object(setup_windows.shutil, 'which', return_value='dotnet' if has_dotnet else None), \
                 mock.patch.object(setup_windows.subprocess, 'run', side_effect=fake_run), \
                 mock.patch('builtins.print', side_effect=lambda *a, **kw: out.append(' '.join(str(x) for x in a))):
                rc = setup_windows.main()
            return rc, '\n'.join(out), calls

        # Exit 0: everything ready
        all_ok = json.dumps([
            {'name': 'LLVM clang (20+)', 'ok': True, 'required': True, 'manual': False, 'how': ''},
            {'name': 'iPhoneOS SDK 26+', 'ok': True, 'required': True, 'manual': True, 'how': 'extract_xip'},
        ])
        rc, _, calls = run_setup(all_ok, post_rc=0)
        self.assertEqual(rc, 0)
        self.assertTrue(any('--json' in c for c in calls))

        # Exit 2: automated tools ready, only manual Apple downloads missing
        manual_only = json.dumps([
            {'name': 'LLVM clang (20+)', 'ok': True, 'required': True, 'manual': False, 'how': ''},
            {'name': 'iPhoneOS SDK 26+', 'ok': False, 'required': True, 'manual': True, 'how': 'extract Xcode.xip'},
            {'name': 'Metal compiler (iphoneos)', 'ok': False, 'required': True, 'manual': True, 'how': 'install Metal tools'},
        ])
        rc, text, _ = run_setup(manual_only, post_rc=1)
        self.assertEqual(rc, 2)
        self.assertIn('extract Xcode.xip', text)
        self.assertIn('install Metal tools', text)

        # Exit 1: automated required item still missing
        auto_missing = json.dumps([
            {'name': 'LLVM clang (20+)', 'ok': False, 'required': True, 'manual': False, 'how': 'install LLVM'},
            {'name': 'iPhoneOS SDK 26+', 'ok': False, 'required': True, 'manual': True, 'how': 'extract Xcode.xip'},
        ])
        rc, _, _ = run_setup(auto_missing, post_rc=1)
        self.assertEqual(rc, 1)

        # Exit 1: automated install command failed even if only manual items remain
        rc, text, _ = run_setup(manual_only, post_rc=1, plan_cmds=[['pip', 'install', 'lz4']], cmd_rc=1)
        self.assertEqual(rc, 1)
        self.assertIn('lz4', text)

        # Exit 1: --prepare-tools failed even if only manual items remain
        rc, text, _ = run_setup(manual_only, post_rc=1, prepare_rc=1)
        self.assertEqual(rc, 1)
        self.assertIn('native .NET tools', text)

        # Exit 1: malformed / non-JSON output from doctor.py --json
        rc, text, _ = run_setup('not json output', post_rc=1)
        self.assertEqual(rc, 1)
        self.assertIn('invalid JSON', text)

    def test_batch_launchers_python_312_and_error_handling(self):
        repo = WIN.parent
        setup_bat = (repo / 'Setup-Windows.bat').read_text(encoding='utf-8')
        gui_bat = (repo / 'Build-IPA-GUI.bat').read_text(encoding='utf-8')

        for name, content in (('Setup-Windows.bat', setup_bat), ('Build-IPA-GUI.bat', gui_bat)):
            self.assertIn('sys.version_info >= (3,12)', content, f'{name} must accept Python 3.12+')
            self.assertIn('tkinter', content, f'{name} must check tkinter')
            self.assertIn('3.14 3.13 3.12', content, f'{name} must probe 3.14, 3.13, and 3.12')

        # Setup-Windows.bat must check errorlevel 2 before errorlevel 1 and exit 0 on manual-only
        idx2 = setup_bat.index('if errorlevel 2 goto manual')
        idx1 = setup_bat.index('if errorlevel 1 goto fail', idx2)
        self.assertLess(idx2, idx1)
        manual_section = setup_bat.split(':manual', 1)[1].split(':fail', 1)[0]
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
        dialog_text = app._doctor_box.get('1.0', 'end')
        self.assertIn('[APPLE]', dialog_text)
        self.assertIn('(manual Apple download)', dialog_text)
        self.assertNotIn('[MISS]', dialog_text)

    def test_gui_startup_crash_dialog_and_logging(self):
        spec = importlib.util.spec_from_loader('gui_crash_test', SourceFileLoader('gui_crash_test', str(WIN / 'gui.pyw')))
        gui = importlib.util.module_from_spec(spec)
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

