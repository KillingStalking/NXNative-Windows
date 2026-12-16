"""Library, GUI queue, setup and release checks. No game data, keys or network required."""
import hashlib
import importlib.util
from importlib.machinery import SourceFileLoader
import json
import os
from pathlib import Path
import runpy
import shutil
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
            os.environ.pop('NXW_IOS_SDK', None)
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
        with mock.patch.object(os, 'rename', side_effect=flaky_rename):
            with self.assertRaises(updates.UpdateError) as ctx:
                updates.apply_swap(target=install, staged=staged2, relaunch=False, retry_timeout=0.0, error_log=err_log)
        self.assertIn('restored', str(ctx.exception))
        self.assertEqual((install / 'win/VERSION').read_text(encoding='ascii').strip(), 'win-v2.10.0')
        self.assertTrue(err_log.is_file())
        self.assertIn('file is locked', err_log.read_text(encoding='utf-8'))

    @unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
    def test_gui_toolchain_path_picker_and_update_guards(self):
        import doctor
        import toolchain as tc

        spec = importlib.util.spec_from_loader('gui_upd_test', SourceFileLoader('gui_upd_test', str(WIN / 'gui.pyw')))
        gui = importlib.util.module_from_spec(spec)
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



