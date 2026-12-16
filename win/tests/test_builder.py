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


