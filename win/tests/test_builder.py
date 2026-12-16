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
            footer = next(w for w in win.winfo_children() if w.winfo_class() == 'Frame' and any(c.winfo_class() == 'Button' for c in w.winfo_children()))
            buttons = {b.cget('text'): b for b in footer.winfo_children() if b.winfo_class() == 'Button'}
            self.assertTrue({'Move up', 'Move down', 'Remove from queue', 'Clear Queue'}.issubset(buttons))
            body = next(w for w in win.winfo_children() if any(c.winfo_class() == 'Treeview' for c in w.winfo_children()))
            table = next(c for c in body.winfo_children() if c.winfo_class() == 'Treeview')

            # Attempting to remove or move the running item at index 0 warns and does not mutate queue
            with mock.patch.object(gui.messagebox, 'showwarning') as warn:
                table.selection_set('0')
                buttons['Remove from queue'].invoke()
                buttons['Move down'].invoke()
                table.selection_set('1')
                buttons['Move up'].invoke()
                self.assertEqual(warn.call_count, 3)
            self.assertEqual([g['id'] for g in app.library.queue], ids)

            # Reorder and remove waiting items while active build runs
            table.selection_set('3')
            buttons['Move up'].invoke()
            self.assertEqual([g['id'] for g in app.library.queue], [ids[0], ids[1], ids[3], ids[2]])
            self.assertEqual([g['id'] for g in library.Library(app.library.path).queue], [ids[0], ids[1], ids[3], ids[2]])

            table.selection_set('1')
            buttons['Move down'].invoke()
            self.assertEqual([g['id'] for g in app.library.queue], [ids[0], ids[3], ids[1], ids[2]])

            table.selection_set('2')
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

