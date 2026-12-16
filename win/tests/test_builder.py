"""Library, GUI queue, setup and release checks. No game data, keys or network required."""
import hashlib
import importlib.util
from importlib.machinery import SourceFileLoader
import json
import os
from pathlib import Path
import plistlib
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


