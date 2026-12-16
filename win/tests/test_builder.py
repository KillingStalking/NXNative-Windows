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

    def test_gui_truncate_helpers(self):
        spec = importlib.util.spec_from_loader('gui_trunc', SourceFileLoader('gui_trunc', str(WIN / 'gui.pyw')))
        gui = importlib.util.module_from_spec(spec)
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

