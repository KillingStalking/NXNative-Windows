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
        gui = importlib.util.module_from_spec(spec)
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


