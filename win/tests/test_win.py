#!/usr/bin/env python3
# Unit tests of the Windows port's pure-Python parts: python win/tests/test_win.py
import lzma, os, plistlib, struct, subprocess, sys, tempfile, unittest, zipfile, zlib
from unittest import mock
from pathlib import Path

WIN = Path(__file__).resolve().parents[1]
REPO = WIN.parent
sys.path.insert(0, str(WIN))
sys.path.insert(0, str(WIN / 'sdk'))
import xcrun, build_app, extract_xip, toolchain, sync_helper


class Toolchain(unittest.TestCase):
    def test_metal_tool_prefers_inner_toolchain_over_wrapper_shim(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for rel in ('bin/metal.exe', 'metal/32022/bin/metal.exe', 'metal/32023/bin/metal.exe'):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b'')
            old = os.environ.get('NXW_METAL_TOOLS')
            os.environ['NXW_METAL_TOOLS'] = str(root)
            try:
                got = toolchain.metal_tool('iphoneos', 'metal')
            finally:
                if old is None: os.environ.pop('NXW_METAL_TOOLS', None)
                else: os.environ['NXW_METAL_TOOLS'] = old
            self.assertEqual(got, root / 'metal/32023/bin/metal.exe')

    def test_cfg_raises_typed_error_on_invalid_json(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / 'toolchain.json'
            cfg.write_text('{"ios_sdk": "C:\\Users\\me\\iPhoneOS.sdk"}\n', encoding='utf-8')
            old_cfg, old_cache = toolchain.CONFIG, toolchain._CFG_CACHE
            try:
                toolchain.CONFIG = cfg
                toolchain._CFG_CACHE = (None, None, None, {})
                with self.assertRaises(toolchain.ToolchainConfigError) as ctx:
                    toolchain._cfg()
                self.assertIsInstance(ctx.exception, ValueError)
                msg = str(ctx.exception)
                self.assertIn(str(cfg), msg)
                self.assertIn('line 1', msg)
                self.assertIn('column', msg)
                self.assertIn('backslash', msg.lower())

                cfg.write_text('["not", "an", "object"]\n', encoding='utf-8')
                toolchain._CFG_CACHE = (None, None, None, {})
                with self.assertRaises(toolchain.ToolchainConfigError):
                    toolchain._cfg()
            finally:
                toolchain.CONFIG = old_cfg
                toolchain._CFG_CACHE = old_cache


class Xcrun(unittest.TestCase):
    def test_ios_min_becomes_target(self):
        a = xcrun.metal_args('iphoneos', ['-c', '-mios-version-min=18.0', '-fmetal-math-mode=relaxed', 'x.metal', '-o', 'x.air'])
        i = a.index('-target')
        self.assertEqual(a[i + 1], 'air64-apple-ios18.0')
        self.assertNotIn('-mios-version-min=18.0', a)

    def test_macos_gets_default_target(self):
        a = xcrun.metal_args('macosx', ['-c', '-fpreserve-invariance', 'x.metal', '-o', 'x.air'])
        self.assertEqual(a[0], '-target')
        self.assertTrue(a[1].startswith('air64-apple-macos'))

    def test_version_query_untouched(self):
        self.assertEqual(xcrun.metal_args('iphoneos', ['--version']), ['--version'])


class Shim(unittest.TestCase):
    def run_mapped(self, code):
        env = dict(os.environ, PYTHONPATH=str(WIN / 'pyshim'), NXW_SHIM_TRACE='1')
        return subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=env)

    @unittest.skipUnless(os.name == 'nt', 'the shim is active on Windows only')
    def test_which_python3_and_cdll(self):
        r = self.run_mapped(
            'import subprocess, ctypes\n'
            'p = subprocess.run(["which", "python"], capture_output=True, text=True); print("which", p.returncode, bool(p.stdout.strip()))\n'
            'p = subprocess.run(["python3", "-c", "print(42)"], capture_output=True, text=True); print("py3", p.stdout.strip())\n'
            'print("clone", getattr(ctypes.CDLL(None), "clonefile", None))'
        )
        self.assertIn('which 0 True', r.stdout, r.stderr)
        self.assertIn('py3 42', r.stdout)
        self.assertIn('clone None', r.stdout)

    @unittest.skipUnless(os.name == 'nt', 'the shim is active on Windows only')
    def test_vfs3_zstd_uses_git_dll(self):
        r = self.run_mapped(
            'import ctypes, pathlib, sitecustomize, subprocess, tempfile\n'
            'from unittest.mock import patch\n'
            'with tempfile.TemporaryDirectory() as d:\n'
            '    dll = pathlib.Path(d) / "libzstd.dll"\n'
            '    dll.touch()\n'
            '    result = subprocess.CompletedProcess([], 0, d + "\\n")\n'
            '    with (patch("shutil.which", return_value="git.exe"),\n'
            '          patch.object(subprocess, "run", return_value=result) as run,\n'
            '          patch.object(sitecustomize, "_CDLL") as load):\n'
            '        ctypes.CDLL("libzstd.dylib")\n'
            '        assert run.call_args.args[0] == ["git.exe", "--exec-path"]\n'
            '        load.assert_called_once_with(dll)\n'
        )
        self.assertEqual(r.returncode, 0, r.stderr)

    @unittest.skipUnless(os.name == 'nt', 'the shim is active on Windows only')
    def test_xlate_and_build_ipa_mapping(self):
        r = self.run_mapped(
            'import sitecustomize, subprocess\n'
            'try: subprocess.run(["C:/r/dm/gfx/tools/dmsh_xlate_bin/dmsh_xlate", "--source-sha"], capture_output=True)\nexcept OSError: pass\n'
            'try: subprocess.run(["bash", "C:/r/dm/ios/tools/build_ipa.sh", "out.ipa"], capture_output=True)\nexcept OSError: pass\n'
        )
        # Uses native win/build/tools/dmsh_xlate/dmsh_xlate.exe when built, else falls back to dotnet dmsh_xlate.dll
        has_exe = "dmsh_xlate.exe', '--source-sha']" in r.stderr
        has_dll = "dmsh_xlate.dll', '--source-sha']" in r.stderr
        self.assertTrue(has_exe or has_dll, r.stderr)
        self.assertIn("build_app.py', 'out.ipa']", r.stderr)


@unittest.skipUnless(os.name == 'nt', 'Windows CRT pipe handling')
class Arm32Translation(unittest.TestCase):
    def test_thumb_records_are_binary(self):
        import shutil
        zig = shutil.which('zig') or WIN / 'build/tools/zig/ziglang/zig.exe'
        if not Path(zig).is_file():
            self.skipTest('requires the optional ARM32 Zig toolchain')
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            exe = root / 'arm32_xlate.exe'
            subprocess.run([zig, 'cc', REPO / 'dm/tools/arm32_xlate.c', '-o', exe], check=True)
            text = struct.pack('<I', 0xe1a00000) * 8
            (root / 'in.bin').write_bytes(text)
            # PC 26 starts with the Windows text-mode EOF byte. Keep it and the following record.
            records = b''.join(struct.pack('<4I', pc, 0, 0, 0xe1a00000) for pc in (24, 26, 28))
            subprocess.run([exe, '--raw', root / 'in.bin', root / 'tr.bin', root / 'tr.idx', '--thumb'],
                           input=records, capture_output=True, check=True)
            entries = (root / 'tr.idx').read_bytes()[16 + len(text):]
            self.assertEqual([pc for pc, _ in struct.iter_unpack('<II', entries)], [25, 27, 29])


class HostSources(unittest.TestCase):
    def test_repeat_embed_keeps_normalized_paths_and_tracks_binary_changes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'main.fixups.tsv').write_text('# ARCH\t32\n', encoding='utf-8')
            for ext in ('bin', 'tr.bin', 'tr.idx'):
                (root / f'main.{ext}').write_bytes(bytes(16))
            modules = [('', root, root / 'RomFS', ['main'])]
            asm, _ = build_app.build_embed(root, modules)
            expected = asm.read_text(encoding='utf-8')
            self.assertIn((root / 'main.tr.bin').as_posix(), expected)
            os.utime(asm, (1000000000, 1000000000))
            old = asm.stat().st_mtime_ns
            build_app.build_embed(root, modules)
            self.assertEqual(asm.stat().st_mtime_ns, old)
            self.assertEqual(asm.read_text(encoding='utf-8'), expected)
            asm.write_text('stale output', encoding='utf-8')
            build_app.build_embed(root, modules)
            self.assertEqual(asm.read_text(encoding='utf-8'), expected)
            os.utime(asm, (1000000000, 1000000000))
            os.utime(root / 'main.tr.bin', (1000000000, 1000000000))
            build_app.build_embed(root, modules)
            self.assertGreater(asm.stat().st_mtime_ns, old)

    def test_module_sections_match_ios_loader(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            script = REPO / 'dm/ios/tools/gen_embed.py'
            asm = root / 'embed.S'
            fixups = root / 'main.fixups.tsv'
            fixups.write_text('# ARCH\t32\n', encoding='utf-8')
            for ext in ('bin', 'tr.bin', 'tr.idx'):
                (root / f'main.{ext}').write_bytes(bytes(16))
            flags = build_app.py(script, '--tag', 'p1', root, asm, 'main')
            text = asm.read_text(encoding='utf-8')
            self.assertEqual(flags, '-Wl,-segprot,__DMp1mainW,rw,rw')
            tr_part = text.split('.section __TEXT,__dmp1maintr')[1].split('.section')[0]
            self.assertIn(f'.incbin "{os.path.abspath(root / "main.tr.bin")}", 0x0, 0x10', tr_part)
            self.assertIn('.p2align 14', tr_part)
            self.assertIn('.space 0x3ff0', tr_part)
            img_part = text.split('.section __DMp1mainW,__img')[1].split('.section')[0]
            self.assertIn(f'.incbin "{os.path.abspath(root / "main.bin")}"\n', img_part)
            self.assertIn('.p2align 14', img_part)
            self.assertNotIn('.space', img_part)
            ix_part = text.split('.section __DATA,__dmp1mainix')[1].split('.section')[0]
            self.assertIn(f'.incbin "{os.path.abspath(root / "main.tr.idx")}"\n', ix_part)
            self.assertIn('.p2align 3', ix_part)
            self.assertNotIn('.space', ix_part)
            self.assertNotIn('.p2align 14', ix_part)
            fixups.write_text('# TEXT_END 4000\n# PATCH_OFF c000\n# KEY_PAGE_OFF 8000\n# KEY_PAGE_SIZE 4000\n', encoding='utf-8')
            (root / 'main.patched.bin').write_bytes(bytes(0x10000))
            build_app.py(script, root, asm, 'main')
            text = asm.read_text(encoding='utf-8')
            self.assertIn('__TEXT,__dmmainx0', text)
            self.assertIn('__TEXT,__dmmainx1', text)
            self.assertNotIn('.tr.bin', text)

    def test_generated_host_headers(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(build_app, 'build_host_msl') as msl:
            profile = Path(d) / 'profile'
            build_app.build_host_headers('010051D00E3A4000', profile)
            self.assertTrue((profile / 'game_profile.h').is_file())
            bridges = (profile / 'arm32_bridges_gen.h').read_text(encoding='utf-8')
            self.assertIn('g_gen_bridges[]', bridges)
            self.assertIn('nvnProgramSetShaders', bridges)
            msl.assert_called_once()

    def test_matches_makefile(self):
        items, incs = build_app.host_sources(Path('gen/x'), Path('gen/msl'))
        files = [f for f, _, _ in items]
        names = {f.name for f in files}
        self.assertIn('main.c', names)
        self.assertIn('entry.S', names)
        self.assertIn('arm32_entry.S', names)
        self.assertIn('hle_arm32.c', names)
        self.assertIn('save_sync.c', names)
        self.assertIn('save_sync_apple.m', names)
        self.assertIn('session_events.c', names)
        self.assertIn('lan_discovery.m', names)
        self.assertIn('hle_ssl_apple.m', names)
        self.assertIn('Network', build_app.FRAMEWORKS_BASE)
        self.assertIn('Security', build_app.FRAMEWORKS_BASE)
        self.assertIn('Photos', build_app.FRAMEWORKS_BASE)
        self.assertNotIn('front_mac.m', names)
        self.assertNotIn('audio_input_mac.m', names)
        self.assertTrue(any(f.parent.name == 'nvn' for f in files))
        self.assertTrue(any('libvpx' in str(f) for f in files))
        self.assertTrue(any('dav1d' in str(f) for f in files))
        self.assertTrue(any('opus' in str(f) for f in files))
        self.assertIn('vk_spirv.cpp', names)
        self.assertIn('spirv_msl.cpp', names)
        self.assertTrue(any('spirv-cross' in str(f) for f in files))
        self.assertTrue(all(f.exists() for f in files))
        self.assertEqual(incs[0], (REPO / 'dm/gfx/nvn/include').resolve())


class Plist(unittest.TestCase):
    def test_keys(self):
        p = build_app.info_plist('org.nxnative.x', 'Game', '1.2.1', 'public.app-category.games', False, 'en-US', '27.3', '24C5049b', True)
        self.assertEqual(p['CFBundleExecutable'], 'DmIOS')
        self.assertEqual(p['MinimumOSVersion'], '26.0')
        self.assertIn('NSLocalNetworkUsageDescription', p)
        self.assertEqual(p['NSBonjourServices'], ['_http._tcp'])
        self.assertIn('NSPhotoLibraryAddUsageDescription', p)
        self.assertEqual(p['UIApplicationSceneManifest']['UISceneConfigurations']['UIWindowSceneSessionRoleApplication'][0]['UISceneDelegateClassName'], 'SceneDelegate')
        self.assertEqual(p['UIApplicationSceneManifest']['UISceneConfigurations']['UIWindowSceneSessionRoleExternalDisplayNonInteractive'][0]['UISceneDelegateClassName'], 'DmTVSceneDelegate')
        plistlib.dumps(p, fmt=plistlib.FMT_BINARY)


def odc(name, mode, data=b'', ino=1):
    n = name.encode() + b'\0'
    h = b'070707' + b'%06o' % 0 + b'%06o' % ino + b'%06o' % mode + b'%06o' % 0 * 2 + b'%06o' % 1 + b'%06o' % 0 + b'%011o' % 0 + b'%06o' % len(n) + b'%011o' % len(data)
    return h + n + data


class Xip(unittest.TestCase):
    @staticmethod
    def _build_xip(cpio):
        half = len(cpio) // 2
        body = b'pbzx' + struct.pack('>Q', 1 << 24)
        for part in (cpio[:half], cpio[half:]):
            c = lzma.compress(part, format=lzma.FORMAT_XZ)
            body += struct.pack('>QQ', 1 << 24, len(c)) + c
        toc = (f'<?xml version="1.0"?><xar><toc><file id="1"><name>Content</name><data><offset>0</offset><length>{len(body)}</length>'
               '<encoding style="application/octet-stream"/></data></file></toc></xar>').encode()
        tc_z = zlib.compress(toc)
        return b'xar!' + struct.pack('>HHQQI', 28, 1, len(tc_z), len(toc), 0) + tc_z + body

    def test_extracts_only_the_sdk(self):
        sdk = './Xcode.app/Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/'
        cpio = (odc('./Xcode.app/Contents/Info.plist', 0o100644, b'skip me') + odc(sdk + 'iPhoneOS.sdk', 0o040755) +
                odc(sdk + 'iPhoneOS.sdk/SDKSettings.json', 0o100644, b'{"Version": "27.3"}', ino=7) +
                odc(sdk + 'iPhoneOS.sdk/usr/lib/libz.tbd', 0o120755, b'libz.1.tbd') + odc(sdk + 'iPhoneOS.sdk/usr/lib/libz.1.tbd', 0o100644, b'tbd', ino=8) +
                odc(sdk + 'iPhoneOS.sdk/usr/include/canary.h', 0o100644, b'NULLcanary' + b'\0' * 6, ino=9) +
                odc('./Xcode.app/Contents/Developer/Platforms/MacOSX.platform/x/canary.h', 0o100644, b'#define REAL 1\n\0', ino=9) +
                odc(sdk + 'iPhoneOS.sdk/F.framework/Versions/Current', 0o120755, b'A') + odc(sdk + 'iPhoneOS.sdk/F.framework/Headers', 0o120755, b'Versions/Current/Headers') +
                odc(sdk + 'iPhoneOS.sdk/F.framework/Versions/A/Headers/f.h', 0o100644, b'int f;', ino=10) +
                odc(sdk + 'iPhoneOS27.3.sdk', 0o120755, b'iPhoneOS.sdk') + odc('TRAILER!!!', 0))
        xip = self._build_xip(cpio)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'x.xip'; p.write_bytes(xip); out = Path(d) / 'out'
            with mock.patch.object(sys, 'argv', ['extract_xip.py', str(p), str(out)]):
                extract_xip.main()
            self.assertEqual((out / 'iPhoneOS.sdk/SDKSettings.json').read_bytes(), b'{"Version": "27.3"}')
            self.assertEqual((out / 'iPhoneOS.sdk/usr/lib/libz.tbd').read_bytes(), b'tbd')
            self.assertFalse((out / 'Info.plist').exists())
            self.assertFalse((out / 'iPhoneOS27.3.sdk').exists())
            self.assertEqual((out / 'iPhoneOS.sdk/usr/include/canary.h').read_bytes(), b'#define REAL 1\n\0')
            self.assertEqual((out / 'iPhoneOS.sdk/F.framework/Headers/f.h').read_bytes(), b'int f;')

    def test_rejects_path_traversal_and_symlink_escape(self):
        sdk = './Xcode.app/Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/'
        cpio = (
            odc(sdk + 'iPhoneOS.sdk', 0o040755, b'', ino=1) +
            odc(sdk + 'iPhoneOS.sdk/SDKSettings.json', 0o100644, b'{"Version": "27.3"}', ino=2) +
            odc(sdk + '../zipslip_canary.txt', 0o100644, b'zipslip-marker\n', ino=3) +
            odc(sdk + '../hardlink_canary.txt', 0o100644, b'NULLcanary' + b'\0' * 6, ino=4) +
            odc('./Xcode.app/Contents/Developer/Platforms/MacOSX.platform/x/carrier.txt', 0o100644, b'hardlink-marker\n', ino=4) +
            odc(sdk + 'iPhoneOS.sdk/leak_canary.txt', 0o120755, b'../../host_canary.txt', ino=5) +
            odc(sdk + '../escape_dir', 0o040755, b'', ino=6) +
            odc(sdk + '/abs_canary.txt', 0o100644, b'abs-marker\n', ino=7) +
            odc(sdk + '..\\win_canary.txt', 0o100644, b'win-marker\n', ino=8) +
            odc(sdk + 'C:drive_canary.txt', 0o100644, b'drive-marker\n', ino=9) +
            odc(sdk + 'iPhoneOS.sdk/root_link', 0o120755, b'..', ino=10) +
            odc(sdk + 'iPhoneOS.sdk/abs_link', 0o120755, b'/etc/passwd', ino=11) +
            odc(sdk + 'iPhoneOS.sdk/win_link', 0o120755, b'C:\\Windows\\win.ini', ino=12) +
            odc(sdk + 'iPhoneOS.sdk/F.framework/Other/up.h', 0o100644, b'int up;', ino=13) +
            odc(sdk + 'iPhoneOS.sdk/F.framework/Versions/A/Headers/up.h', 0o120755, b'../../../Other/up.h', ino=14) +
            odc(sdk + 'iPhoneOS27.3.sdk', 0o120755, b'iPhoneOS.sdk', ino=15) +
            odc('TRAILER!!!', 0, b'', ino=0)
        )
        xip = self._build_xip(cpio)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'host_canary.txt').write_bytes(b'host-secret\n')
            p = root / 'evil.xip'; p.write_bytes(xip); out = root / 'out'
            with mock.patch.object(sys, 'argv', ['extract_xip.py', str(p), str(out)]):
                extract_xip.main()
            self.assertFalse((root / 'zipslip_canary.txt').exists())
            self.assertFalse((root / 'hardlink_canary.txt').exists())
            self.assertFalse((root / 'escape_dir').exists())
            self.assertFalse((root / 'win_canary.txt').exists())
            self.assertFalse((out / 'abs_canary.txt').exists())
            self.assertFalse((out / 'C:drive_canary.txt').exists())
            self.assertFalse((out / 'iPhoneOS.sdk/leak_canary.txt').exists())
            self.assertFalse((out / 'iPhoneOS.sdk/root_link').exists())
            self.assertFalse((out / 'iPhoneOS.sdk/abs_link').exists())
            self.assertFalse((out / 'iPhoneOS.sdk/win_link').exists())
            self.assertFalse((out / 'iPhoneOS27.3.sdk').exists())
            self.assertEqual((out / 'iPhoneOS.sdk/SDKSettings.json').read_bytes(), b'{"Version": "27.3"}')
            self.assertEqual((out / 'iPhoneOS.sdk/F.framework/Versions/A/Headers/up.h').read_bytes(), b'int up;')

    def test_safe_child_and_materialize_reject_escaped_symlinks(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            out = root / 'out'; (out / 'iPhoneOS.sdk').mkdir(parents=True)
            for bad in ('', '.', './', '/', '/etc/passwd', '//host/share', '\\foo', 'a\\..\\b',
                        'C:foo', 'C:/foo', 'C:\\foo', '../escape', 'iPhoneOS.sdk/../../escape', 'a\x00b'):
                self.assertIsNone(extract_xip.safe_child(out, bad), f'expected None for {bad!r}')
            self.assertEqual(extract_xip.safe_child(out, 'iPhoneOS.sdk/a/b'), (out / 'iPhoneOS.sdk/a/b').resolve())
            host_file = root / 'secret.txt'; host_file.write_bytes(b'secret')
            links = [
                ('../outside.txt', 'iPhoneOS.sdk/a'),
                ('iPhoneOS.sdk/to_root', '..'),
                ('iPhoneOS.sdk/to_host', '../../secret.txt'),
                ('iPhoneOS.sdk/to_win_drive', 'C:/secret.txt'),
                ('iPhoneOS.sdk/to_unc', '\\\\server\\share\\file'),
            ]
            if os.name != 'nt':
                (out / 'iPhoneOS.sdk/preexisting_escape').symlink_to(host_file)
                links.append(('iPhoneOS.sdk/via_symlink', 'preexisting_escape'))
            extract_xip.materialize(out, links)
            self.assertFalse((root / 'outside.txt').exists())
            self.assertFalse((out / 'iPhoneOS.sdk/to_root').exists())
            self.assertFalse((out / 'iPhoneOS.sdk/to_host').exists())
            self.assertFalse((out / 'iPhoneOS.sdk/to_win_drive').exists())
            self.assertFalse((out / 'iPhoneOS.sdk/to_unc').exists())
            if os.name != 'nt':
                self.assertFalse((out / 'iPhoneOS.sdk/via_symlink').exists())


class PackIpa(unittest.TestCase):
    def test_exec_bit_on_windows(self):
        with tempfile.TemporaryDirectory() as d:
            app = Path(d) / 'DmIOS.app'; app.mkdir()
            (app / 'DmIOS').write_bytes(b'\xcf\xfa\xed\xfe')
            (app / 'Info.plist').write_bytes(b'x')
            ipa = Path(d) / 'a.ipa'
            subprocess.run([sys.executable, str(REPO / 'dm/ios/tools/pack_ipa.py'), str(ipa), '--exec', 'Payload/DmIOS.app/DmIOS', f'Payload/DmIOS.app={app}'], check=True, capture_output=True)
            with zipfile.ZipFile(ipa) as z:
                modes = {i.filename: i.external_attr >> 16 for i in z.infolist()}
            self.assertEqual(modes['Payload/DmIOS.app/DmIOS'] & 0o777, 0o755)
            self.assertEqual(modes['Payload/DmIOS.app/Info.plist'] & 0o777, 0o644 if os.name == 'nt' else modes['Payload/DmIOS.app/Info.plist'] & 0o777)

    def test_repeat_pack_replaces_existing_ipa_and_idx(self):
        with tempfile.TemporaryDirectory() as d:
            app = Path(d) / 'DmIOS.app'; app.mkdir()
            (app / 'DmIOS').write_bytes(b'\xcf\xfa\xed\xfe')
            (app / 'Info.plist').write_bytes(b'v1')
            ipa = Path(d) / 'a.ipa'
            cmd = [sys.executable, str(REPO / 'dm/ios/tools/pack_ipa.py'), str(ipa), '--exec', 'Payload/DmIOS.app/DmIOS', f'Payload/DmIOS.app={app}']
            subprocess.run(cmd, check=True, capture_output=True)
            self.assertTrue((Path(d) / 'a.ipa.idx').is_file())
            for env, content in ((None, b'v2-plain'), (dict(os.environ, PYTHONPATH=str(WIN / 'pyshim')), b'v3-shimmed')):
                (app / 'Info.plist').write_bytes(content)
                r = subprocess.run(cmd, capture_output=True, text=True, env=env)
                self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
                with zipfile.ZipFile(ipa) as z:
                    self.assertEqual(z.read('Payload/DmIOS.app/Info.plist'), content)


    def test_external_msl_export_writes_app_ready_image_outside_ipa(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'b-test'; source.mkdir()
            (source / 'k_b.metallib').write_bytes(b'compiled shader')
            (source / 'k_b.json').write_text('{"chain":"test"}', encoding='utf-8')
            (source / 'inputs.tsv').write_text('inputs\\tfixture\\n', encoding='utf-8')
            (source / 'shader.metal').write_text('not used by the app', encoding='utf-8')
            external = root / 'game.ipa.external'
            build_app.export_external_msl(external, [('b-test', source)])
            image = external / 'msl/b-test.img'
            self.assertTrue(image.is_file())
            view = build_app.shader_lib.view(image)
            self.assertTrue((view / 'k_b.metallib').is_file())
            self.assertTrue((view / 'k_b.json').is_file())
            self.assertTrue((view / 'inputs.tsv').is_file())
            self.assertFalse((view / 'shader.metal').exists())
            self.assertTrue((source / 'shader.metal').is_file())


class ProbeMetalTT(unittest.TestCase):
    def test_probe_reports_unsupported_target_and_accepts_supported(self):
        orig_tool = build_app.tc.metal_tool
        orig_run = build_app.subprocess.run
        build_app.tc.metal_tool = lambda sdk, name: Path('metal-tt.exe')
        def fake_run(args, **kw):
            ver = args[args.index('-ios-version-min') + 1]
            if ver == '27.0':
                return subprocess.CompletedProcess(args, 1, '', "metal-tt.exe: Architectures not supported for deployment target 'iOS 27.0': 'applegpu_g18p'\n")
            return subprocess.CompletedProcess(args, 0, '', '')
        build_app.subprocess.run = fake_run
        try:
            err = build_app.probe_metal_tt('g18p', '27.0')
            self.assertIsNotNone(err)
            assert err is not None
            self.assertIn("iOS 27.0", err)
            self.assertIsNone(build_app.probe_metal_tt('g18p', '26.0'))
        finally:
            build_app.tc.metal_tool = orig_tool
            build_app.subprocess.run = orig_run


class ProcGroupWin(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows proc_group stop_all guard')
    def test_stop_all_on_windows(self):
        sys.path.insert(0, str(REPO / 'dm/tools'))
        import proc_group
        g = proc_group.Group([sys.executable, '-c', 'import time; time.sleep(30)'], grace=1.0)
        try:
            proc_group.stop_all([g])
            self.assertTrue(g.done)
            self.assertIsNotNone(g.p.poll())
        finally:
            if g.p.poll() is None: g.p.kill(); g.p.wait()


class RomfsPosix(unittest.TestCase):
    def test_romfs_os_uses_posix_separators(self):
        sys.path.insert(0, str(REPO / 'dm/tools'))
        import romfs
        with tempfile.TemporaryDirectory() as d:
            sub = Path(d) / 'Effect'
            sub.mkdir()
            f = sub / 'AncientBall.sesetlist'
            f.write_bytes(b'x')
            (Path(d) / 'Effect0').mkdir()
            (Path(d) / 'Effect0' / 'Other.bin').write_bytes(b'y')
            walked = sorted((romfs.os.path.join(dp, fn), romfs.os.path.relpath(romfs.os.path.join(dp, fn), d))
                            for dp, _, fs in romfs.os.walk(d) for fn in fs)
            self.assertEqual([r for _, r in walked], ['Effect/AncientBall.sesetlist', 'Effect0/Other.bin'])
            self.assertTrue(all('\\' not in p and '\\' not in r for p, r in walked))
            self.assertEqual(romfs.os.sep, '/')
            self.assertEqual(romfs.os.path.normpath('../../../Game/Shaders/Test.uexp'), '../../../Game/Shaders/Test.uexp')
            self.assertEqual(romfs.os.path.join(romfs.os.path.dirname('a/b/c'), 'd'), 'a/b/d')


class LinkFilelist(unittest.TestCase):
    def test_link_uses_filelist_for_many_objects(self):
        seen = {}
        orig_run = build_app.subprocess.run
        orig_rt = build_app.compat_rt_needed
        def fake_run(args, **kw):
            seen['args'] = list(args)
            i = args.index('-filelist')
            seen['filelist'] = Path(args[i + 2]).read_text(encoding='utf-8').splitlines()
            return subprocess.CompletedProcess(args, 0, '', '')
        build_app.subprocess.run = fake_run
        build_app.compat_rt_needed = lambda _: None
        try:
            objs = [Path(f'C:/Users/Test/Very Long Game Folder Name/build/obj/file_{i:03d}.o') for i in range(300)]
            build_app.link(Path('clang'), Path('sdk'), objs, ['Foundation', 'Metal'], ['-Wl,-sectcreate,a,b,c'], Path('DmIOS'))
        finally:
            build_app.subprocess.run = orig_run
            build_app.compat_rt_needed = orig_rt
        self.assertEqual(seen['filelist'], [str(o) for o in objs])
        self.assertIn('-lc++', seen['args'])
        self.assertLess(sum(len(a) + 1 for a in seen['args']), 4096)


class BuildAppUpstreamMirrors(unittest.TestCase):
    def test_info_plist_includes_bluetooth_usage_description(self):
        pl = build_app.info_plist(
            'org.nxnative.test', 'Test', '1.0', 'public.app-category.games',
            False, 'en-US', '26.0', '23A', False,
        )
        self.assertIn('NSBluetoothAlwaysUsageDescription', pl)
        self.assertTrue(pl['NSBluetoothAlwaysUsageDescription'])

    def test_copy_program_tables_prefers_gz_manifest_and_allows_missing_vk_shader_map(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            gd = root / 'profile'; gd.mkdir()
            patched = root / 'patched'; patched.mkdir()
            (patched / 'main.fixups.tsv').write_text('', encoding='utf-8')
            (patched / 'main.gates.tsv').write_text('', encoding='utf-8')
            (patched / 'main.cuts.tsv').write_text('', encoding='utf-8')
            (patched / 'main.obs.tsv').write_text('', encoding='utf-8')
            (gd / 'pso_manifest.tsv').write_text('old', encoding='utf-8')
            (gd / 'pso_manifest.tsv.gz').write_bytes(b'\x1f\x8bnew')
            vnacp = root / 'control.nacp'; vnacp.write_bytes(b'nacp')
            td = root / 'out'
            prof = type('Prof', (), {'dir': gd})()
            seen = {}
            orig_py = build_app.py
            def fake_py(*args, **kw):
                seen['py_args'] = args
                return 'ok'
            build_app.py = fake_py
            try:
                build_app.copy_program_tables('0100', prof, patched, vnacp, 'vulkan', td, {}, extra_patched=[root / 'p1'])
            finally:
                build_app.py = orig_py
            self.assertTrue((td / 'pso_manifest.tsv.gz').is_file())
            self.assertFalse((td / 'pso_manifest.tsv').exists())
            self.assertFalse((td / 'shader_map.tsv').exists())
            self.assertIn(root / 'p1', seen['py_args'])

    def test_copy_program_tables_copies_optional_exefs_tsv(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            gd = root / 'profile'; gd.mkdir()
            patched = root / 'patched'; patched.mkdir()
            for name in ('main.fixups.tsv', 'main.gates.tsv', 'main.cuts.tsv', 'main.obs.tsv', 'main.exefs.tsv', 'subsdk0.exefs.tsv'):
                (patched / name).write_text(f'# {name}\n', encoding='utf-8')
            vnacp = root / 'control.nacp'; vnacp.write_bytes(b'nacp')
            td = root / 'out'
            prof = type('Prof', (), {'dir': gd})()
            with mock.patch.object(build_app, 'py', return_value='ok'):
                build_app.copy_program_tables('0100', prof, patched, vnacp, 'none', td, {})
            self.assertEqual((td / 'main.exefs.tsv').read_text(encoding='utf-8'), '# main.exefs.tsv\n')
            self.assertEqual((td / 'subsdk0.exefs.tsv').read_text(encoding='utf-8'), '# subsdk0.exefs.tsv\n')

    def _run_check_program(self, root, modules_spec, prof_arch=''):
        gd = root / 'profile'; gd.mkdir(exist_ok=True)
        (gd / 'game.tsv').write_text('title_id\t0100\n', encoding='utf-8')
        patched = root / 'patched'; patched.mkdir(exist_ok=True)
        romfs = root / 'romfs'; romfs.mkdir(exist_ok=True)
        (romfs / 'marker.bin').write_bytes(b'ok')
        msl = root / 'msl'; msl.mkdir(exist_ok=True)
        for name, fixups_bytes, extra_exts in modules_spec:
            if fixups_bytes is not None:
                (patched / f'{name}.fixups.tsv').write_bytes(fixups_bytes)
            for ext in extra_exts:
                (patched / f'{name}.{ext}').write_bytes(b'x')
        prof = type('Prof', (), {
            'dir': gd,
            'get': lambda self, k, default='': {'romfs_marker': 'marker.bin', 'arch': prof_arch}.get(k, default),
        })()
        gm = type('GM', (), {'load': lambda self, gid: prof})()
        mod_names = ' '.join(name for name, _, _ in modules_spec)
        with mock.patch.object(build_app, 'py', return_value=mod_names):
            return build_app.check_program(gm, 'v1', '0100', patched, romfs, msl, 'none')

    def test_check_program_uses_per_module_arm32_headers_and_64bit_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            # Mixed modules: space/tab # ARCH 32, hex # ARCH 0x32 with non-UTF-8 comment, and 64-bit fallback (even with prof arch='32')
            _, mods, gfx, _ = self._run_check_program(
                root,
                [
                    ('main', b'# ARCH 32\n', ('bin', 'tr.bin', 'tr.idx')),
                    ('subsdk0', b'# ARCH\t32 # comment\n', ('bin', 'tr.bin', 'tr.idx')),
                    ('subsdk1', b'# note \xff\xfe\n# ARCH 0x32\n', ('bin', 'tr.bin', 'tr.idx')),
                    ('sdk', b'# ARCH 64\n', ('patched.bin',)),
                    ('rtld', b'# ARCH 320\n', ('patched.bin',)),
                ],
                prof_arch='32',
            )
            self.assertEqual(mods, ['main', 'subsdk0', 'subsdk1', 'sdk', 'rtld'])
            self.assertEqual(gfx, 'none')

    def test_check_program_fails_on_missing_module_files(self):
        cases = [
            # Missing <module>.fixups.tsv
            [('main', b'# TEXT_END 4000\n', ('patched.bin',)), ('sdk', None, ('patched.bin',))],
            # Missing ARM32 tr.idx when # ARCH 32 is present
            [('main', b'# ARCH 32\n', ('bin', 'tr.bin'))],
            # Missing ARM32 bin when # ARCH 0x32 is present
            [('main', b'# ARCH\t0x32\n', ('tr.bin', 'tr.idx'))],
            # Missing 64-bit patched.bin when no ARM32 header is present
            [('main', b'# TEXT_END 4000\n', ())],
        ]
        for idx, spec in enumerate(cases):
            with self.subTest(case=idx), tempfile.TemporaryDirectory() as d:
                with self.assertRaises(SystemExit):
                    self._run_check_program(Path(d), spec)

    def test_region_skip_accepts_mac_only_kwarg(self):
        import ast
        src = (WIN / 'build_ipa_windows.py').read_text(encoding='utf-8')
        tree = ast.parse(src)
        fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'region_skip')
        arg_names = [a.arg for a in fn.args.args]
        self.assertIn('mac_only', arg_names)

    def test_resolve_pso_gpus_calls_game_py_without_game_arg(self):
        env = {'DM_PSO_GPUS': 'g18p,g19p'}
        with mock.patch.object(build_app, 'py', return_value='g18p,g19p') as py_mock:
            got = build_app.resolve_pso_gpus(env)
        self.assertEqual(got, 'g18p,g19p')
        py_mock.assert_called_once_with(build_app.DM / 'games/game.py', 'pso-gpus', env=env)
        src = (WIN / 'build_app.py').read_text(encoding='utf-8')
        self.assertNotRegex(src, r'\bpso_mtl4\b')
        self.assertNotRegex(src, r'\bpso_gpu\b')

    def test_pso_skip_message_matches_upstream(self):
        self.assertEqual(
            build_app.pso_skip_message({}, 'none', True),
            'no pipeline archive (DM_PSO_GPUS unset; DM_PSO_GPUS=g18p builds one)',
        )
        self.assertEqual(
            build_app.pso_skip_message({}, 'none', False),
            'no pipeline archive (DM_PSO_GPUS unset; DM_PSO_GPUS=g18p builds one, no shader_pairs.tsv)',
        )
        self.assertEqual(
            build_app.pso_skip_message({'DM_PSO_GPUS': ''}, '', True),
            'no pipeline archive (DM_PSO_GPUS=empty)',
        )
        self.assertEqual(
            build_app.pso_skip_message({'DM_PSO_GPUS': ''}, '', False),
            'no pipeline archive (DM_PSO_GPUS=empty, no shader_pairs.tsv)',
        )
        self.assertEqual(
            build_app.pso_skip_message({'DM_PSO_GPUS': 'none'}, 'none', True),
            'no pipeline archive (DM_PSO_GPUS=none)',
        )
        self.assertEqual(
            build_app.pso_skip_message({'DM_PSO_GPUS': 'none'}, 'none', False),
            'no pipeline archive (DM_PSO_GPUS=none, no shader_pairs.tsv)',
        )
        self.assertEqual(
            build_app.pso_skip_message({'DM_PSO_GPUS': 'g18p'}, 'g18p', False),
            'no pipeline archive (DM_PSO_GPUS=g18p, no shader_pairs.tsv)',
        )


class DerivedProfileSymlink(unittest.TestCase):
    """Shader-only profiles use the original patches.py without copying or linking it."""
    CHILD = r'''
import importlib.util, sys, tempfile
from pathlib import Path
repo = Path(sys.argv[1]); sys.path.insert(0, str(repo / 'dm/games')); import game
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', repo / 'scripts/build_ipa_from_nsp.py')
up = importlib.util.module_from_spec(spec); sys.modules['build_ipa_from_nsp'] = up; spec.loader.exec_module(up)
sys.path.insert(0, str(repo / 'dm/tools')); import nacp, profile_guess; up.nacp, up.pg = nacp, profile_guess   # main() imports these before any step
def refuse(self, target, target_is_directory=False): raise AssertionError('unexpected symlink')
Path.symlink_to = refuse
with tempfile.TemporaryDirectory() as d:
    root = Path(d); src = root / 'repo' / '0100000000AB0000'; src.mkdir(parents=True)
    (src / 'game.tsv').write_text('title_id\t0100000000AB0000\nname\tTest\nmodules\tmain\n', encoding='utf-8')
    (src / 'patches.py').write_text('CUTS = {}\n', encoding='utf-8'); (src / 'README.md').write_text('note\n', encoding='utf-8')
    ver = root / 'v0'; ver.mkdir(); out = root / 'work' / 'profile' / '0100000000AB0000'
    up.derive_profile(game.Game(src), out, 'v0', ver, ['main'], shader_only=True)
    print('files', sorted(p.name for p in out.iterdir()))
'''

    def test_shader_only_profile_without_symlink_privilege(self):
        env = dict(os.environ, PYTHONPATH=str(WIN / 'pyshim'), PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
        r = subprocess.run([sys.executable, '-c', self.CHILD, str(REPO)], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertIn("files ['README.md', 'game.tsv']", r.stdout, r.stderr[-2000:])


class AesShim(unittest.TestCase):
    CHILD = r'''
import ctypes, sys
sys.path.insert(0, sys.argv[1])
import aes
# NIST FIPS 197 C.1 (AES-128 ECB)
assert aes.decrypt(bytes.fromhex('000102030405060708090a0b0c0d0e0f'), bytes.fromhex('69c4e0d86a7b0430d8cdb78070b4c55a')) == bytes.fromhex('00112233445566778899aabbccddeeff')
# NIST FIPS 197 C.3 (AES-256 ECB)
assert aes.decrypt(bytes.fromhex('000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f'), bytes.fromhex('8ea2b7ca516745bfeafc49904b496089')) == bytes.fromhex('00112233445566778899aabbccddeeff')
# NIST SP 800-38A F.2.1 (AES-128 CBC, 2 blocks)
iv = bytes.fromhex('000102030405060708090a0b0c0d0e0f')
ct = bytes.fromhex('7649abac8119b246cee98e9b12e9197d5086cb9b507219ee95db113a917678b2')
pt = bytes.fromhex('6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51')
assert aes.decrypt(bytes.fromhex('2b7e151628aed2a6abf7158809cf4f3c'), ct, iv=iv) == pt
assert aes.decrypt(bytes.fromhex('000102030405060708090a0b0c0d0e0f'), b'') == b''
print('aes ok')
'''

    def test_aes_ecb_and_cbc_vectors(self):
        env = dict(os.environ, PYTHONPATH=str(WIN / 'pyshim'))
        if os.name != 'nt': env['NXW_LINUX'] = '1'
        r = subprocess.run([sys.executable, '-c', self.CHILD, str(REPO / 'dm/tools')], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn('aes ok', r.stdout)

    def test_cccrypt_posix_openssl_dispatch(self):
        code = r'''
import ctypes, os
cc = ctypes.CDLL('/usr/lib/libSystem.B.dylib').CCCrypt
calls = []
class FakeLib:
    EVP_aes_256_cbc = staticmethod(lambda: 0x1234)
    def EVP_CIPHER_CTX_new(self): return 0x5678
    def EVP_CIPHER_CTX_free(self, ctx): calls.append(('free', ctx))
    def EVP_CipherInit_ex(self, ctx, cipher, eng, key, iv, enc):
        calls.append(('init', cipher, len(key), len(iv), enc)); return 1
    def EVP_CIPHER_CTX_set_padding(self, ctx, pad):
        calls.append(('pad', pad)); return 1
    def EVP_CipherUpdate(self, ctx, out, outl, src, srclen):
        ctypes.memmove(out, b'P' * srclen, srclen); outl._obj.value = srclen; return 1
    def EVP_CipherFinal_ex(self, ctx, out, outl):
        outl._obj.value = 0; return 1
cc._load_libcrypto = lambda: FakeLib()
orig_name = os.name
try:
    os.name = 'posix'
    out, moved = ctypes.create_string_buffer(16), ctypes.c_size_t()
    rc = cc(1, 0, 0, b'K' * 32, 32, b'I' * 16, b'C' * 16, 16, out, 16, ctypes.byref(moved))
finally:
    os.name = orig_name
assert rc == 0 and moved.value == 16 and out.raw == b'P' * 16
assert ('init', 0x1234, 32, 16, 0) in calls and ('pad', 0) in calls and ('free', 0x5678) in calls
print('openssl ok')
'''
        env = dict(os.environ, PYTHONPATH=str(WIN / 'pyshim'))
        if os.name != 'nt': env['NXW_LINUX'] = '1'
        r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn('openssl ok', r.stdout)


class Mods(unittest.TestCase):
    def test_parse_ips_and_ips32(self):
        import mods
        ips = b'PATCH' + b'\x00\x01\x20' + b'\x00\x04' + b'\x1f\x20\x03\xd5' + b'\x00\x02\x00' + b'\x00\x00' + b'\x00\x03\xaa' + b'EOF'
        self.assertEqual(mods.parse_ips(ips), [(0x120, b'\x1f\x20\x03\xd5'), (0x200, b'\xaa\xaa\xaa')])
        ips32 = b'IPS32' + b'\x00\x01\x00\x04' + b'\x00\x02' + b'\xde\xad' + b'EEOF'
        self.assertEqual(mods.parse_ips(ips32), [(0x10004, b'\xde\xad')])
        with self.assertRaises(ValueError):
            mods.parse_ips(b'NOPE!')

    def test_parse_pchtxt(self):
        import mods
        text = '''
@nsobid-AABBCCDD11223344
@flag offset_shift 0x100
@enabled
00000010 1F2003D5 // nop
00000020 "hi"
@disabled
00000030 DEADBEEF
@stop
00000040 CAFEBABE
'''
        groups = mods.parse_pchtxt(text)
        self.assertEqual(groups, [('aabbccdd11223344', [(0x110, bytes.fromhex('1f2003d5')), (0x120, b'hi\0')])])

    def test_find_and_overlay_romfs(self):
        import mods
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            romfs = root / 'romfs'; (romfs / 'data').mkdir(parents=True)
            (romfs / 'data/a.bin').write_bytes(b'base-a')
            (romfs / 'data/b.bin').write_bytes(b'base-b')
            mroot = root / 'mods'
            (mroot / '01_mod/exefs').mkdir(parents=True)
            (mroot / '01_mod/exefs/aabb.ips').write_bytes(b'PATCHEOF')
            (mroot / '01_mod/romfs/data').mkdir(parents=True)
            (mroot / '01_mod/romfs/data/a.bin').write_bytes(b'mod1-a')
            (mroot / '02_mod/romfs/data').mkdir(parents=True)
            (mroot / '02_mod/romfs/data/a.bin').write_bytes(b'mod2-a')
            (mroot / '02_mod/romfs/data/c.bin').write_bytes(b'mod2-c')
            patches, rdirs = mods.find(mroot)
            self.assertEqual([p.name for p in patches], ['aabb.ips'])
            self.assertEqual(len(rdirs), 2)
            out = root / 'merged'
            logs = []
            mods.overlay_romfs(romfs, rdirs, out, log=logs.append)
            self.assertEqual((out / 'data/a.bin').read_bytes(), b'mod2-a')
            self.assertEqual((out / 'data/b.bin').read_bytes(), b'base-b')
            self.assertEqual((out / 'data/c.bin').read_bytes(), b'mod2-c')
            # Second call reuses the stamped folder
            logs.clear()
            mods.overlay_romfs(romfs, rdirs, out, log=logs.append)
            self.assertTrue(any('reusing' in m for m in logs))

    def test_overlay_romfs_image_replaces_and_adds(self):
        import mods
        sys.path.insert(0, str(REPO / 'dm/tools'))
        import romfs_image
        def _read_entry(img, idx, path):
            isdir, off, sz = idx[path]
            self.assertFalse(isdir)
            with open(img, 'rb') as f:
                f.seek(off)
                return f.read(sz)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            base_dir = root / 'base'; (base_dir / 'Data').mkdir(parents=True)
            (base_dir / 'Data/a.bin').write_bytes(b'orig-aaaa')
            (base_dir / 'Data/b.bin').write_bytes(b'orig-bbbb')
            src_img = root / 'RomFS.img'
            romfs_image.pack(base_dir, src_img)

            m1 = root / 'mods/01_first/romfs'; (m1 / 'data').mkdir(parents=True)
            (m1 / 'data/a.bin').write_bytes(b'mod1-a')
            m2 = root / 'mods/02_second/romfs'; (m2 / 'data').mkdir(parents=True); (m2 / 'Extra').mkdir(parents=True)
            (m2 / 'data/a.bin').write_bytes(b'mod2-longer-replacement!')
            (m2 / 'Extra/new.txt').write_bytes(b'brand-new-file')

            dst_img = root / 'RomFS.mods.img'
            logs = []
            mods.overlay_romfs_image(src_img, [m1, m2], dst_img, log=logs.append)
            self.assertTrue(dst_img.is_file())
            idx = romfs_image.read_index(dst_img)
            self.assertEqual(_read_entry(dst_img, idx, 'Data/a.bin'), b'mod2-longer-replacement!')
            self.assertEqual(_read_entry(dst_img, idx, 'Data/b.bin'), b'orig-bbbb')
            self.assertEqual(_read_entry(dst_img, idx, 'Extra/new.txt'), b'brand-new-file')

            # Second call reuses the stamped image
            logs.clear()
            mods.overlay_romfs_image(src_img, [m1, m2], dst_img, log=logs.append)
            self.assertTrue(any('reusing' in m for m in logs))

            # Changing a mod file invalidates the stamp and rebuilds
            (m2 / 'Extra/new.txt').write_bytes(b'updated-new-file!')
            logs.clear()
            mods.overlay_romfs_image(src_img, [m1, m2], dst_img, log=logs.append)
            self.assertFalse(any('reusing' in m for m in logs))
            idx2 = romfs_image.read_index(dst_img)
            self.assertEqual(_read_entry(dst_img, idx2, 'Extra/new.txt'), b'updated-new-file!')

    def test_discover_and_build_id_preview(self):
        import mods
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            mroot = root / 'mods'
            match_bid = 'aabbccdd11223344aabbccdd11223344'
            other_bid = 'deadbeef00000000deadbeef00000000'
            (mroot / '60fps/exefs').mkdir(parents=True)
            (mroot / '60fps/exefs/60fps.pchtxt').write_text(f'@nsobid-{match_bid.upper()}\n@enabled\n00000100 1F2003D5\n', encoding='utf-8')
            (mroot / 'old_patch/exefs').mkdir(parents=True)
            (mroot / 'old_patch/exefs' / f'{other_bid}.ips').write_bytes(b'PATCHEOF')
            (mroot / 'hd_textures/romfs/data').mkdir(parents=True)
            (mroot / 'hd_textures/romfs/data/tex.bin').write_bytes(b'tex')
            atmo = mroot / 'atmosphere/contents/010015100B514000'
            (atmo / 'exefs').mkdir(parents=True)
            (atmo / 'exefs' / f'{match_bid}.ips').write_bytes(b'PATCHEOF')
            (atmo / 'romfs/data').mkdir(parents=True)
            (atmo / 'romfs/data/ui.bin').write_bytes(b'ui')

            # Without extracted ExeFS -> code patches are unverified, RomFS-only is none
            unverified = {e['id']: e for e in mods.discover(mroot)}
            self.assertEqual(set(unverified), {'60fps', 'old_patch', 'hd_textures', 'atmosphere/contents/010015100B514000'})
            self.assertEqual(unverified['60fps']['content_type'], 'code')
            self.assertEqual(unverified['60fps']['patch_count'], 1)
            self.assertEqual(unverified['60fps']['build_status'], 'unverified')
            self.assertEqual(unverified['old_patch']['build_status'], 'unverified')
            self.assertEqual(unverified['hd_textures']['content_type'], 'romfs')
            self.assertEqual(unverified['hd_textures']['build_status'], 'none')
            self.assertEqual(unverified['atmosphere/contents/010015100B514000']['content_type'], 'both')
            self.assertEqual(unverified['atmosphere/contents/010015100B514000']['name'], '010015100B514000 (Atmosphere)')

            # With synthetic 0x50-byte NSO0 header in build_dir/extract/v65536/ExeFS/main (no decompression)
            build_dir = root / '010015100B514000_build'
            exefs = build_dir / 'extract/v65536/ExeFS'
            exefs.mkdir(parents=True)
            hdr = bytearray(0x50)
            hdr[0:4] = b'NSO0'
            hdr[0x40:0x50] = bytes.fromhex(match_bid)
            (exefs / 'main').write_bytes(bytes(hdr))

            checked = {e['id']: e for e in mods.discover(mroot, build_dir=build_dir, version='v65536')}
            self.assertEqual(checked['60fps']['build_status'], 'matched')
            self.assertEqual(checked['60fps']['matched_modules'], ['main'])
            self.assertEqual(checked['old_patch']['build_status'], 'mismatched')
            self.assertEqual(checked['hd_textures']['build_status'], 'none')
            self.assertEqual(checked['atmosphere/contents/010015100B514000']['build_status'], 'matched')

    def test_filtered_find_load_order_and_stamp_invalidation(self):
        import mods
        sys.path.insert(0, str(REPO / 'dm/tools'))
        import romfs_image
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            mroot = root / 'mods'
            (mroot / '01_alpha/exefs').mkdir(parents=True)
            (mroot / '01_alpha/exefs/1111.ips').write_bytes(b'PATCHEOF')
            (mroot / '01_alpha/romfs/data').mkdir(parents=True)
            (mroot / '01_alpha/romfs/data/a.bin').write_bytes(b'alpha')
            (mroot / '02_beta/exefs').mkdir(parents=True)
            (mroot / '02_beta/exefs/2222.ips').write_bytes(b'PATCHEOF')
            (mroot / '02_beta/romfs/data').mkdir(parents=True)
            (mroot / '02_beta/romfs/data/a.bin').write_bytes(b'beta')

            # Default None returns all in sorted order
            p_all, r_all = mods.find(mroot, selected=None)
            self.assertEqual([p.name for p in p_all], ['1111.ips', '2222.ips'])
            self.assertEqual([r.parent.name for r in r_all], ['01_alpha', '02_beta'])

            # Empty list disables all
            self.assertEqual(mods.find(mroot, selected=[]), ([], []))

            # Reversed selection puts 01_alpha last so 01_alpha wins RomFS conflicts
            p_rev, r_rev = mods.find(mroot, selected=['02_beta', '01_alpha'])
            self.assertEqual([p.name for p in p_rev], ['2222.ips', '1111.ips'])
            self.assertEqual([r.parent.name for r in r_rev], ['02_beta', '01_alpha'])

            base_dir = root / 'base'; (base_dir / 'data').mkdir(parents=True)
            (base_dir / 'data/a.bin').write_bytes(b'stock')
            out_dir = root / 'merged'
            logs = []
            mods.overlay_romfs(base_dir, r_all, out_dir, log=logs.append)
            self.assertEqual((out_dir / 'data/a.bin').read_bytes(), b'beta')

            # Reordering invalidates stamp and makes alpha win
            logs.clear()
            mods.overlay_romfs(base_dir, r_rev, out_dir, log=logs.append)
            self.assertFalse(any('reusing' in m for m in logs))
            self.assertEqual((out_dir / 'data/a.bin').read_bytes(), b'alpha')

            # Same for RomFS.img overlay
            src_img = root / 'RomFS.img'
            romfs_image.pack(base_dir, src_img)
            dst_img = root / 'RomFS.mods.img'
            mods.overlay_romfs_image(src_img, r_all, dst_img, log=lambda _: None)
            logs.clear()
            mods.overlay_romfs_image(src_img, r_rev, dst_img, log=logs.append)
            self.assertFalse(any('reusing' in m for m in logs))
            idx = romfs_image.read_index(dst_img)
            _, off, sz = idx['data/a.bin']
            with open(dst_img, 'rb') as f:
                f.seek(off)
                self.assertEqual(f.read(sz), b'alpha')

    def _make_nso(self, path, bid_hex, text_bytes=None):
        """Write a minimal uncompressed page-aligned NSO0 binary with the given 16-byte build ID."""
        seg0 = text_bytes if text_bytes is not None else (b'\x00' * 0x1000)
        seg1 = b'\x00' * 0x1000
        seg2 = b'\x00' * 0x1000
        hdr = bytearray(0x100)
        hdr[0:4] = b'NSO0'
        struct.pack_into('<I', hdr, 0x0c, 0)   # uncompressed
        fo0 = 0x100
        fo1 = fo0 + len(seg0)
        fo2 = fo1 + len(seg1)
        struct.pack_into('<III', hdr, 0x10, fo0, 0x0000, len(seg0))
        struct.pack_into('<III', hdr, 0x20, fo1, len(seg0), len(seg1))
        struct.pack_into('<III', hdr, 0x30, fo2, len(seg0) + len(seg1), len(seg2))
        hdr[0x40:0x50] = bytes.fromhex(bid_hex.ljust(32, '0')[:32])
        Path(path).write_bytes(bytes(hdr) + seg0 + seg1 + seg2)

    def test_inspect_prebuild_issues_and_valid_mods(self):
        import mods
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            # Clean valid mods: zero issues
            clean = root / 'clean_mods'
            (clean / '60fps/exefs').mkdir(parents=True)
            (clean / '60fps/exefs/aabbccdd.ips').write_bytes(b'PATCH' + b'\x00\x01\x00' + b'\x00\x04' + b'\x1f\x20\x03\xd5' + b'EOF')
            (clean / '60fps/exefs/patch.pchtxt').write_text('@nsobid-AABBCCDD\n@enabled\n00000100 1F2003D5\n', encoding='utf-8')
            (clean / 'tex/romfs/data').mkdir(parents=True)
            (clean / 'tex/romfs/data/not_a_code_mod.ips').write_bytes(b'raw romfs data')
            info_ok = mods.inspect(clean)
            self.assertEqual(info_ok['issues'], [])
            self.assertEqual(info_ok['misplaced_ips'], [])
            self.assertEqual(len(info_ok['patches']), 2)
            self.assertEqual(len(info_ok['romfs']), 1)

            # Problematic mods: misplaced .ips, invalid IPS header, inactive .pchtxt, malformed line
            bad = root / 'bad_mods'
            (bad / 'wrong_dir').mkdir(parents=True)
            (bad / 'wrong_dir/11223344.ips').write_bytes(b'PATCHEOF')
            (bad / 'broken_ips/exefs').mkdir(parents=True)
            (bad / 'broken_ips/exefs/11223344.ips').write_bytes(b'NOT_AN_IPS')
            (bad / 'inactive/exefs').mkdir(parents=True)
            (bad / 'inactive/exefs/60fps.pchtxt').write_text('@nsobid-11223344\n00000100 1F2003D5\n', encoding='utf-8')
            (bad / 'malformed/exefs').mkdir(parents=True)
            (bad / 'malformed/exefs/bad.pchtxt').write_text('@nsobid-11223344\n@enabled\n00000100 NOTHEX\n', encoding='utf-8')
            info_bad = mods.inspect(bad)
            codes = {it['code'] for it in info_bad['issues']}
            self.assertEqual(codes, {'misplaced_ips', 'invalid_ips', 'inactive_pchtxt', 'malformed_pchtxt'})
            self.assertEqual(len(info_bad['misplaced_ips']), 1)
            misplaced_msg = next(it['message'] for it in info_bad['issues'] if it['code'] == 'misplaced_ips')
            self.assertIn('exefs/', misplaced_msg)

    def test_cuts_for_diagnostics_and_red_warnings(self):
        import mods
        bid = 'aabbccdd11223344556677889900aabb'
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            exe_dir = root / 'ExeFS'; exe_dir.mkdir()
            self._make_nso(exe_dir / 'main', bid)

            # 1) Valid .ips and .pchtxt apply cleanly with zero [RED] warnings
            ok_dir = root / 'ok_mods'
            (ok_dir / 'good/exefs').mkdir(parents=True)
            ips_data = b'PATCH' + b'\x00\x01\x04' + b'\x00\x04' + b'\x1f\x20\x03\xd5' + b'EOF'
            p_ips = ok_dir / 'good/exefs' / f'{bid}.ips'
            p_ips.write_bytes(ips_data)
            p_pch = ok_dir / 'good/exefs/extra.pchtxt'
            p_pch.write_text(f'@nsobid-{bid}\n@enabled\n00000108 C0035FD6\n', encoding='utf-8')
            logs = []
            cuts, diags = mods.cuts_for([p_ips, p_pch], exe_dir, ['main'], registered={}, log=logs.append, mods_dir=ok_dir)
            self.assertEqual(len(cuts.get(bid, [])), 2)
            self.assertTrue(all(x['status'] == 'applied' and x['applied'] == 1 and x['skipped'] == 0 for x in diags))
            self.assertFalse(any('[RED]' in m for m in logs))

            # 2) Mismatch, overlap, OOB, invalid IPS, inactive pchtxt, malformed pchtxt all emit [RED] + structured diagnostics
            bad_dir = root / 'bad_mods'
            (bad_dir / 'm/exefs').mkdir(parents=True)
            p_mismatch = bad_dir / 'm/exefs/deadbeef11223344.ips'
            p_mismatch.write_bytes(ips_data)
            p_invalid = bad_dir / 'm/exefs/bad.ips'
            p_invalid.write_bytes(b'NOPE!')
            p_inactive = bad_dir / 'm/exefs/inactive.pchtxt'
            p_inactive.write_text(f'@nsobid-{bid}\n00000104 1F2003D5\n', encoding='utf-8')
            p_partial = bad_dir / 'm/exefs/partial.pchtxt'
            p_partial.write_text(
                f'@nsobid-{bid}\n@enabled\n'
                '00000104 1F2003D5\n'      # overlaps registered cut at offset 0x4
                '00009000 1F2003D5\n'      # out of bounds
                '00000108 GGGG\n'          # malformed line
                '0000010C C0035FD6\n',     # valid!
                encoding='utf-8',
            )
            registered = {bid: [[0x4, '00000000', '1f2003d5', 'profile cut']]}
            logs.clear()
            cuts2, diags2 = mods.cuts_for(
                [p_mismatch, p_invalid, p_inactive, p_partial],
                exe_dir, ['main'], registered=registered, log=logs.append, mods_dir=bad_dir,
            )
            self.assertEqual(len(cuts2.get(bid, [])), 1)
            self.assertEqual(cuts2[bid][0][0], 0x0c)
            by_file = {Path(d_item['file']).name: d_item for d_item in diags2}
            self.assertEqual(by_file['deadbeef11223344.ips']['status'], 'skipped')
            self.assertEqual(by_file['deadbeef11223344.ips']['reasons'][0]['code'], 'build_id_mismatch')
            self.assertEqual(by_file['bad.ips']['status'], 'skipped')
            self.assertEqual(by_file['bad.ips']['reasons'][0]['code'], 'invalid_ips')
            self.assertEqual(by_file['inactive.pchtxt']['status'], 'skipped')
            self.assertEqual(by_file['inactive.pchtxt']['reasons'][0]['code'], 'inactive_pchtxt')
            self.assertEqual(by_file['partial.pchtxt']['status'], 'partial')
            self.assertEqual(by_file['partial.pchtxt']['applied'], 1)
            partial_codes = {r['code'] for r in by_file['partial.pchtxt']['reasons']}
            self.assertEqual(partial_codes, {'profile_overlap', 'out_of_bounds', 'malformed_pchtxt'})
            self.assertTrue(any('[RED]' in m and 'not a module of this game version' in m for m in logs))
            self.assertTrue(any('[RED]' in m and 'overlaps a cut' in m for m in logs))
            self.assertTrue(any('[RED]' in m and 'missing @enabled' in m for m in logs))
            self.assertTrue(any('[RED]' in m and 'malformed patch line' in m for m in logs))
            self.assertTrue(any('[RED]' in m and 'outside main' in m for m in logs))


class UpstreamParity(unittest.TestCase):
    def _shim_env(self):
        env = dict(os.environ, PYTHONPATH=str(WIN / 'pyshim'))
        if os.name != 'nt':
            env['NXW_LINUX'] = '1'
        return env

    def test_hook_signatures_match_build_ipa_from_nsp(self):
        code = f"""
import importlib.util, inspect, sys
from pathlib import Path
sys.path.insert(0, {str(WIN)!r})
import build_ipa_windows as biw
spec = importlib.util.spec_from_file_location('_up_sig_check', {str(REPO / 'scripts/build_ipa_from_nsp.py')!r})
up = importlib.util.module_from_spec(spec)
spec.loader.exec_module(up)
hooked = (
    'build_shaders', 'check_prereqs', 'find_nx_extract', 'patch_files',
    'rewrite', 'packed_romfs', 'heap_check', 'region_check', 'toolchain',
    'capture_glslc', 'build_mac_host', 'capture_shaders', 'can_clone',
    'apple_silicon', 'translator_key',
)
orig_sigs = {{name: inspect.signature(getattr(up, name)) for name in hooked}}
biw.install_hooks(up, repo=Path({str(REPO)!r}), xl_exe=Path('dmsh_xlate'), nx_exe=Path('nx_extract'))
for name, orig_sig in orig_sigs.items():
    new_sig = inspect.signature(getattr(up, name))
    o_spec = [(p.name, p.kind, p.default is not inspect.Parameter.empty) for p in orig_sig.parameters.values()]
    n_spec = [(p.name, p.kind, p.default is not inspect.Parameter.empty) for p in new_sig.parameters.values()]
    assert n_spec == o_spec, f'hook signature drift on {{name}}: upstream={{orig_sig}}, win={{new_sig}}'
print('signatures ok')
"""
        r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=self._shim_env())
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn('signatures ok', r.stdout)

    def test_launcher_exports_all_swift_cdecl_symbols(self):
        import re
        cdecl_re = re.compile(r'@_cdecl\("([^"]+)"\)')
        swift_syms = set()
        for sf in sorted((REPO / 'dm/ios/Sources').glob('*.swift')):
            swift_syms.update(cdecl_re.findall(sf.read_text(encoding='utf-8')))
        self.assertTrue(swift_syms, 'expected @_cdecl symbols in dm/ios/Sources/*.swift')
        launcher_m = (WIN / 'ios/Launcher.m').read_text(encoding='utf-8')
        for sym in sorted(swift_syms):
            self.assertRegex(launcher_m, rf'\b{re.escape(sym)}\s*\(', f'win/ios/Launcher.m missing @_cdecl symbol {sym}')

    def test_launcher_accessibility_audit(self):
        import re
        src = (WIN / 'ios/Launcher.m').read_text(encoding='utf-8')
        # Shared static row helpers and announcement helper exist
        for fn in ('post_a11y_announcement', 'add_switch_row', 'add_picker_row', 'add_status_row'):
            self.assertRegex(src, rf'static\s+\w+\s*\*?\s*{fn}\s*\(', f'missing static helper {fn}')
        # All UISwitch allocations go through add_switch_row (only 1 [UISwitch new] inside helper)
        self.assertEqual(len(re.findall(r'\[UISwitch\s+new\]', src)), 1)
        self.assertGreaterEqual(len(re.findall(r'\badd_switch_row\s*\(', src)), 3)  # def + 2 call sites
        # Both menu pickers go through add_picker_row (only 1 showsMenuAsPrimaryAction inside helper)
        self.assertEqual(len(re.findall(r'\.showsMenuAsPrimaryAction\s*=\s*YES', src)), 1)
        self.assertGreaterEqual(len(re.findall(r'\badd_picker_row\s*\(', src)), 3)  # def + 2 call sites
        # Both status rows go through add_status_row; Increased Memory Limit keeps visual bullet but plain a11y value
        self.assertGreaterEqual(len(re.findall(r'\badd_status_row\s*\(', src)), 3)  # def + 2 call sites
        self.assertIn('add_status_row(c, @"Increased Memory Limit", on ? @"● On" : @"● Off", on ? @"On" : @"Off"', src)
        # All three UITextField controls assign accessibilityLabel
        self.assertEqual(len(re.findall(r'tf\.accessibilityLabel\s*=', src)), 3)
        # Choice picker updates accessibilityValue on selection
        self.assertIn('wb.accessibilityValue = o[1];', src)
        # Game title has header trait
        self.assertIn('name.accessibilityTraits |= UIAccessibilityTraitHeader;', src)
        # Memory timer updates memoryCell accessibilityValue
        self.assertIn('w.memoryCell.accessibilityValue = memText;', src)
        # Async status announcements and Play button loading state
        self.assertIn('UIAccessibilityPostNotification(UIAccessibilityAnnouncementNotification', src)
        self.assertIn('UIAccessibilityPostNotification(UIAccessibilityLayoutChangedNotification', src)
        self.assertIn('cfg.showsActivityIndicator = checking;', src)
        self.assertIn('@"Checking iCloud…"', src)
        self.assertIn('post_a11y_announcement(@"Checking iCloud saves")', src)
        self.assertIn('post_a11y_announcement(me.prewarmStatus)', src)
        self.assertIn('post_a11y_announcement(status)', src)
        self.assertIn('post_a11y_announcement(@"Settings reset to tested defaults")', src)

    def test_launcher_dynamic_type_and_adaptive_layout(self):
        launcher_m = (WIN / 'ios/Launcher.m').read_text(encoding='utf-8')
        # Dynamic Type scaling and UIFontMetrics
        self.assertIn('adjustsFontForContentSizeCategory = YES', launcher_m)
        self.assertIn('UIFontMetrics metricsForTextStyle:UIFontTextStyleBody', launcher_m)
        self.assertIn('scaled_bold_font(UIFontTextStyleTitle3)', launcher_m)
        self.assertNotIn('cfg.attributedTitle = [[NSAttributedString alloc] initWithString:@"Play"', launcher_m)
        # Adaptive DmLauncherVC layout and scroll view
        self.assertIn('UIScrollView *cardScroll = [UIScrollView new]', launcher_m)
        self.assertIn('UITraitHorizontalSizeClass.class', launcher_m)
        self.assertIn('UITraitPreferredContentSizeCategory.class', launcher_m)
        self.assertIn('registerForTraitChanges:', launcher_m)
        self.assertNotIn('@available(iOS 17.0, *)', launcher_m)
        self.assertNotIn('traitCollectionDidChange:', launcher_m)
        self.assertIn('UIContentSizeCategoryIsAccessibilityCategory(', launcher_m)
        self.assertIn('playPrefW.priority = UILayoutPriorityDefaultHigh', launcher_m)
        # Accessible touch targets (>= 44pt, no zero insets)
        self.assertNotIn('NSDirectionalEdgeInsetsZero', launcher_m)
        self.assertIn('heightAnchor constraintGreaterThanOrEqualToConstant:44', launcher_m)
        self.assertIn('widthAnchor constraintGreaterThanOrEqualToConstant:44', launcher_m)
        # Shared accessibility row stacking helper in DmSettingsVC
        self.assertIn('configureRowInContentView:', launcher_m)
        self.assertIn('overrideUserInterfaceStyle = UIUserInterfaceStyleDark', launcher_m)

    def test_launcher_advanced_settings_split(self):
        launcher_m = (WIN / 'ios/Launcher.m').read_text(encoding='utf-8')
        # Requirement 1: DmSetting parses level and exposes basic
        self.assertIn('s.level = json_str(d, @"level");', launcher_m)
        self.assertIn('- (BOOL)basic { return [self.level isEqualToString:@"basic"]; }', launcher_m)
        # Requirement 2: DmLauncherModel filtered queries and advanced changed count
        for sel in ('basicSettings', 'sectionsForBasic:(BOOL)basic', 'inSection:(NSString *)sec basic:(BOOL)basic', 'advancedSections', 'advancedChangedCount'):
            self.assertIn(sel, launcher_m)
        # Requirement 3: UINavigationController wrapping DmSettingsVC with Advanced settings row + badge
        self.assertIn('UINavigationController *nav = [[UINavigationController alloc] initWithRootViewController:list];', launcher_m)
        self.assertIn('self.navigationItem.backButtonTitle = @"Back";', launcher_m)
        self.assertIn('UITableViewCellAccessoryDisclosureIndicator', launcher_m)
        self.assertIn('cfg.text = @"Advanced settings";', launcher_m)
        self.assertIn('[self.m advancedChangedCount]', launcher_m)
        self.assertIn('[self.navigationController pushViewController:adv animated:YES];', launcher_m)
        # Requirement 4: DmAdvancedSettingsVC renders non-basic sections, LAN peers, and Reset to tested defaults
        self.assertIn('@interface DmAdvancedSettingsVC : DmSettingsBaseVC <UITextFieldDelegate>', launcher_m)
        adv_start = launcher_m.index('@implementation DmAdvancedSettingsVC')
        settings_start = launcher_m.index('@implementation DmSettingsVC')
        adv_body = launcher_m[adv_start:settings_start]
        settings_body = launcher_m[settings_start:launcher_m.index('@interface DmLauncherVC')]
        self.assertIn('kLanPeersRowMarker', adv_body)
        self.assertIn('Reset to tested defaults', adv_body)
        self.assertIn('[self.m advancedSections]', adv_body)
        self.assertNotIn('kLanPeersRowMarker', settings_body)
        self.assertNotIn('Reset to tested defaults', settings_body)
        self.assertIn('[self.m basicSettings]', settings_body)

    def test_player_facing_copy_has_no_internal_jargon(self):
        import re
        jargon = ('pso_user.tsv', 'DM_USER', 'DM_NICK', 'env.txt', '32 UTF-8 bytes', 'control characters', 'pipelines', 'errno')
        # Check Objective-C @"..." string literals in win/ios/Launcher.m (excluding file path / env key literals)
        launcher_m = (WIN / 'ios/Launcher.m').read_text(encoding='utf-8')
        # Allowed technical literals: file name lookup @"pso_user.tsv" in dm_prewarm_upload_schedule
        for m in re.finditer(r'@"((?:[^"\\]|\\.)*)"', launcher_m):
            lit = m.group(1)
            if lit == 'pso_user.tsv':
                continue
            for term in jargon:
                self.assertNotIn(term, lit, f'jargon {term!r} in win/ios/Launcher.m literal @"{lit}"')
        # Check Swift string literals in LauncherUsers.swift, PrewarmUpload.swift, LauncherRow.swift
        swift_allowed = {
            'dm/ios/Sources/LauncherUsers.swift': {'DM_USER', 'DM_NICK'},
            'dm/ios/Sources/PrewarmUpload.swift': {'pso_user.tsv'},
            'dm/ios/Sources/LauncherRow.swift': {'env.txt', '/dm/env.txt', 'Packed into the app (dm/env.txt)', 'Documents/env.txt'},
        }
        for rel, allowed in swift_allowed.items():
            src = (REPO / rel).read_text(encoding='utf-8')
            for line in src.splitlines():
                stripped = line.strip()
                if stripped.startswith('//'):
                    continue
                for m in re.finditer(r'"((?:[^"\\]|\\.)*)"', line):
                    lit = m.group(1)
                    if lit in allowed or lit.endswith('/env.txt'):
                        continue
                    for term in jargon:
                        self.assertNotIn(term, lit, f'jargon {term!r} in {rel} literal "{lit}"')
        # Check front_ios.m save failure alert keeps stderr errno log but omits errno from alert message
        front_m = (REPO / 'dm/ios/Sources/front_ios.m').read_text(encoding='utf-8')
        fn_start = front_m.index('void front_save_failed(int err)')
        fn_body = front_m[fn_start:front_m.index('\n}', fn_start) + 2]
        self.assertIn('errno=%d', fn_body)
        for m in re.finditer(r'@"((?:[^"\\]|\\.)*)"', fn_body):
            self.assertNotIn('errno', m.group(1))
        # Validation function remains intact
        self.assertIn('dm_account_nick_valid(', launcher_m)

    def test_info_plist_matches_project_yml(self):
        import re, build_app
        yml_lines = (REPO / 'dm/ios/project.yml').read_text(encoding='utf-8').splitlines()
        in_props = False
        prop_keys = []
        for ln in yml_lines:
            if re.match(r'^      properties:\s*$', ln):
                in_props = True
                continue
            if in_props:
                if re.match(r'^    \S', ln) or re.match(r'^      \S', ln) and not ln.startswith('        '):
                    break
                m = re.match(r'^        ([A-Za-z0-9_~]+):', ln)
                if m:
                    prop_keys.append(m.group(1))
        self.assertTrue(prop_keys, 'failed to parse info.properties keys from dm/ios/project.yml')
        pl = build_app.info_plist('org.nxnative.test', 'Test', '1.0', 'public.app-category.games', True, 'en-US', '27.3', '24C5049b', True)
        for k in prop_keys:
            self.assertIn(k, pl, f'win/build_app.py info_plist missing dm/ios/project.yml key {k}')

    def test_mods_wiring_discover_and_packed_romfs(self):
        import build_ipa_windows as biw
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            nsp = root / 'game_nxw'; nsp.mkdir()
            (root / 'mods/my_mod/romfs').mkdir(parents=True)
            (root / 'mods/my_mod/romfs/hello.txt').write_bytes(b'modded!')
            prev = os.environ.pop('NXW_MODS_DIR', None)
            try:
                found = biw._discover_mods_dir(['-k', 'prod.keys', str(nsp)])
                self.assertEqual(found, (root / 'mods').resolve())
                found_br = biw._discover_mods_dir(['--build-root', str(root / 'builds'), '-k', 'prod.keys', str(nsp)])
                self.assertEqual(found_br, (root / 'mods').resolve())
            finally:
                if prev is not None: os.environ['NXW_MODS_DIR'] = prev

            code = f"""
import importlib.util, sys
from pathlib import Path
sys.path.insert(0, {str(WIN)!r})
sys.path.insert(0, {str(REPO / 'dm/tools')!r})
import build_ipa_windows as biw, romfs_image
root = Path({str(root)!r})
base_dir = root / 'base'; base_dir.mkdir()
(base_dir / 'hello.txt').write_bytes(b'stock')
game_dir = root / 'v0'; game_dir.mkdir()
romfs_image.pack(base_dir, game_dir / 'RomFS.img')
spec = importlib.util.spec_from_file_location('_up_mods_check', {str(REPO / 'scripts/build_ipa_from_nsp.py')!r})
up = importlib.util.module_from_spec(spec)
spec.loader.exec_module(up)
up.say = lambda *_a, **_kw: None
biw.install_hooks(up, repo=Path({str(REPO)!r}), mods_dir=root / 'mods')
out_rfs = up.packed_romfs(Path({str(REPO)!r}), game_dir, 0x0100000000000000, trinity_overlay=None)
assert (out_rfs / 'hello.txt').read_bytes() == b'modded!'
print('packed_romfs mods ok')
"""
            r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=self._shim_env())
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertIn('packed_romfs mods ok', r.stdout)

    def test_mods_selection_forwarding_and_order_in_builder(self):
        import build_ipa_windows as biw
        self.assertIsNone(biw._parse_mods_selection(''))
        self.assertEqual(biw._parse_mods_selection('["b", "a"]'), ['b', 'a'])
        self.assertEqual(biw._parse_mods_selection('[]'), [])
        errs = []
        self.assertIsNone(biw._parse_mods_selection('{bad', log=errs.append))
        self.assertTrue(errs)

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'mods/01_first/romfs').mkdir(parents=True)
            (root / 'mods/01_first/romfs/hello.txt').write_bytes(b'first')
            (root / 'mods/02_second/romfs').mkdir(parents=True)
            (root / 'mods/02_second/romfs/hello.txt').write_bytes(b'second')
            # Verify _prepare_mod_cuts respects selected_mods by filtering patch files before cuts_for
            (root / 'mods/01_first/exefs').mkdir(parents=True)
            (root / 'mods/01_first/exefs/aabb.ips').write_bytes(b'PATCHEOF')
            (root / 'mods/02_second/exefs').mkdir(parents=True)
            (root / 'mods/02_second/exefs/ccdd.ips').write_bytes(b'PATCHEOF')
            seen_patches = []
            import mods as mods_mod
            orig_cuts = mods_mod.cuts_for
            try:
                def fake_cuts(pfs, *a, **kw):
                    seen_patches.extend(p.name for p in pfs)
                    return {}
                mods_mod.cuts_for = fake_cuts
                biw._prepare_mod_cuts(root / 'mods', root, ['main'], [], root / 'cuts.json', log=lambda _: None, selected_mods=['02_second'])
                self.assertEqual(seen_patches, ['ccdd.ips'])
                seen_patches.clear()
                self.assertEqual(biw._prepare_mod_cuts(root / 'mods', root, ['main'], [], root / 'cuts.json', log=lambda _: None, selected_mods=[]), (None, None))
                self.assertEqual(seen_patches, [])
            finally:
                mods_mod.cuts_for = orig_cuts
            code = f"""
import importlib.util, sys
from pathlib import Path
sys.path.insert(0, {str(WIN)!r})
sys.path.insert(0, {str(REPO / 'dm/tools')!r})
import build_ipa_windows as biw, romfs_image
root = Path({str(root)!r})
base_dir = root / 'base'; base_dir.mkdir()
(base_dir / 'hello.txt').write_bytes(b'stock')
game_dir = root / 'v0'; game_dir.mkdir()
romfs_image.pack(base_dir, game_dir / 'RomFS.img')
spec = importlib.util.spec_from_file_location('_up_mods_sel', {str(REPO / 'scripts/build_ipa_from_nsp.py')!r})
up = importlib.util.module_from_spec(spec)
spec.loader.exec_module(up)
up.say = lambda *_a, **_kw: None
biw.install_hooks(up, repo=Path({str(REPO)!r}), mods_dir=root / 'mods', selected_mods=['02_second', '01_first'])
out_rfs = up.packed_romfs(Path({str(REPO)!r}), game_dir, 0x0100000000000000, trinity_overlay=None)
assert (out_rfs / 'hello.txt').read_bytes() == b'first'
spec2 = importlib.util.spec_from_file_location('_up_mods_empty', {str(REPO / 'scripts/build_ipa_from_nsp.py')!r})
up2 = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(up2)
up2.say = lambda *_a, **_kw: None
biw.install_hooks(up2, repo=Path({str(REPO)!r}), mods_dir=root / 'mods', selected_mods=[])
out_none = up2.packed_romfs(Path({str(REPO)!r}), game_dir, 0x0100000000000000, trinity_overlay=None)
assert (out_none / 'hello.txt').read_bytes() == b'stock'
print('selected_mods hooks ok')
"""
            r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=self._shim_env())
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertIn('selected_mods hooks ok', r.stdout)

    def test_rewrite_emits_mods_event_for_arm32_and_aarch64(self):
        import build_ipa_windows as biw
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            exe_dir = root / 'ExeFS'; exe_dir.mkdir()
            out_dir = root / 'patched'; out_dir.mkdir()
            (exe_dir / 'main.npdm').write_bytes(b'META')
            bid = '11223344556677889900aabbccddeeff'
            # Minimal uncompressed NSO0
            seg0 = b'\x00' * 0x100
            hdr = bytearray(0x100)
            hdr[0:4] = b'NSO0'
            struct.pack_into('<III', hdr, 0x10, 0x100, 0, len(seg0))
            struct.pack_into('<III', hdr, 0x20, 0x200, len(seg0), 0)
            struct.pack_into('<III', hdr, 0x30, 0x200, len(seg0), 0)
            hdr[0x40:0x50] = bytes.fromhex(bid)
            (exe_dir / 'main').write_bytes(bytes(hdr) + seg0)

            mods_dir = root / 'mods'
            (mods_dir / 'misplaced_mod').mkdir(parents=True)
            (mods_dir / 'misplaced_mod' / f'{bid}.ips').write_bytes(b'PATCHEOF')
            (mods_dir / 'fps_mod/exefs').mkdir(parents=True)
            (mods_dir / 'fps_mod/exefs/wrong.pchtxt').write_text('@nsobid-deadbeef\n@enabled\n00000100 1F2003D5\n', encoding='utf-8')

            def make_fake_up(is_aarch64):
                events, says = [], []
                class FakeProg:
                    def event(self, ev, **fields): events.append({'ev': ev, **fields})
                class FakePg:
                    def aarch64(self, p): return is_aarch64
                class FakeUp:
                    BuildError = RuntimeError
                    TOOL_PATHS = []
                    PROG = FakeProg()
                    pg = FakePg()
                    UE_DECODE_SECS = 1
                    def patch_files(self, repo, exe, m, gid=None): return []
                    def rewrite(self, py, repo, exe, out, env, logs, g, provisional=False, *, romfs=None, dlc_roms=()): return 'rewritten'
                    def packed_romfs(self, repo, game, app, *, trinity_overlay=None, source=None): return source
                    def say(self, msg): says.append(msg)
                return FakeUp(), events, says

            class FakeGame:
                def modules_in(self, exe): return ['main']

            # 1) ARM32 target emits [RED] warnings + mods event with arm32_unsupported
            up32, ev32, say32 = make_fake_up(False)
            biw.install_hooks(up32, repo=REPO, mods_dir=mods_dir)
            self.assertEqual(up32.rewrite(sys.executable, REPO, exe_dir, out_dir, {}, root / 'logs', FakeGame()), 'rewritten')
            self.assertEqual(len(ev32), 1)
            self.assertEqual(ev32[0]['ev'], 'mods')
            self.assertEqual(ev32[0]['applied_patches'], 0)
            self.assertEqual(ev32[0]['skipped_files'], 2)
            all_codes32 = {r['code'] for it in ev32[0]['items'] for r in it['reasons']}
            self.assertIn('arm32_unsupported', all_codes32)
            self.assertIn('misplaced_ips', all_codes32)
            self.assertTrue(any('[RED]' in m and 'ARM32' in m for m in say32))

            # 2) AArch64 target emits [RED] warnings + mods event for misplaced IPS and build-ID mismatch
            up64, ev64, say64 = make_fake_up(True)
            biw.install_hooks(up64, repo=REPO, mods_dir=mods_dir)
            self.assertEqual(up64.rewrite(sys.executable, REPO, exe_dir, out_dir, {}, root / 'logs', FakeGame()), 'rewritten')
            self.assertEqual(len(ev64), 1)
            self.assertEqual(ev64[0]['ev'], 'mods')
            self.assertEqual(ev64[0]['applied_patches'], 0)
            self.assertEqual(ev64[0]['skipped_files'], 2)
            all_codes64 = {r['code'] for it in ev64[0]['items'] for r in it['reasons']}
            self.assertEqual(all_codes64, {'misplaced_ips', 'build_id_mismatch'})
            self.assertTrue(any('[RED]' in m and 'exefs/' in m for m in say64))
            self.assertTrue(any('[RED]' in m and 'not a module of this game version' in m for m in say64))


class SharedObjCache(unittest.TestCase):
    def test_shareable_classification_and_write_if_changed(self):
        import build_app
        with tempfile.TemporaryDirectory() as d:
            gen = Path(d) / 'Gen'; (gen / 'profile').mkdir(parents=True)
            vpx_c = REPO / 'dm/third_party/libvpx/vp8/vp8_dx_iface.c'
            host_c = REPO / 'dm/host/main.c'
            embed_s = gen / 'embed.S'
            self.assertTrue(build_app._is_shareable_item(vpx_c, [REPO / 'dm/third_party/libvpx'], (gen,)))
            self.assertFalse(build_app._is_shareable_item(host_c, [gen / 'profile', REPO / 'dm/host'], (gen,)))
            self.assertFalse(build_app._is_shareable_item(embed_s, [REPO / 'dm/host'], (gen,)))

            hdr = gen / 'profile/game_profile.h'
            self.assertTrue(build_app._write_if_changed(hdr, '#define X 1\n'))
            mt1 = hdr.stat().st_mtime_ns
            self.assertFalse(build_app._write_if_changed(hdr, '#define X 1\n'))
            self.assertEqual(hdr.stat().st_mtime_ns, mt1)
            self.assertTrue(build_app._write_if_changed(hdr, '#define X 2\n'))


class DoctorAndGui(unittest.TestCase):
    def test_doctor_reports_optional_unicorn(self):
        import doctor
        rows = doctor.checks()
        uni = [r for r in rows if 'unicorn' in r['name']]
        self.assertEqual(len(uni), 1)
        self.assertFalse(uni[0]['required'])

    def test_doctor_manual_metadata_and_standalone_exit(self):
        import io, doctor
        rows = doctor.checks()
        for r in rows:
            self.assertIn('manual', r)
            self.assertIsInstance(r['manual'], bool)
        manual_names = {r['name'] for r in rows if r['manual']}
        self.assertEqual(manual_names, {'iPhoneOS SDK 26+', 'Metal compiler'})
        for r in rows:
            if r['manual']:
                self.assertTrue(r['required'], f"{r['name']} must remain required=True")

        only_apple_missing = [
            {'name': 'Python 3.12+', 'ok': True, 'detail': '3.14.0', 'how': '', 'required': True, 'manual': False},
            {'name': 'iPhoneOS SDK 26+', 'ok': False, 'detail': 'not found', 'how': 'extract xip', 'required': True, 'manual': True},
        ]
        buf = io.StringIO()
        with mock.patch.object(doctor, 'checks', return_value=only_apple_missing), \
             mock.patch.object(sys, 'argv', ['doctor.py']), \
             mock.patch.object(sys, 'stdout', buf):
            rc = doctor.main()
        self.assertEqual(rc, 1)
        self.assertIn('[MISSING] iPhoneOS SDK 26+', buf.getvalue())

        all_ok = [dict(r, ok=True) for r in only_apple_missing]
        buf = io.StringIO()
        with mock.patch.object(doctor, 'checks', return_value=all_ok), \
             mock.patch.object(sys, 'argv', ['doctor.py']), \
             mock.patch.object(sys, 'stdout', buf):
            rc = doctor.main()
        self.assertEqual(rc, 0)

    def test_doctor_unified_metal_check_and_missing_count(self):
        import doctor
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            xl = root / 'dmsh_xlate'; xl.write_bytes(b'')
            nx = root / 'nx_extract'; nx.write_bytes(b'')
            font = root / 'font.ttf'; font.write_bytes(b'')
            fake_tool = root / 'tool'; fake_tool.write_bytes(b'')
            ios_m = root / 'ios_metal.exe'; ios_m.write_bytes(b'')
            ios_ml = root / 'ios_metallib.exe'; ios_ml.write_bytes(b'')
            mac_m = root / 'mac_metal.exe'; mac_m.write_bytes(b'')
            mac_ml = root / 'mac_metallib.exe'; mac_ml.write_bytes(b'')

            def fake_run(cmd):
                if '--list-sdks' in cmd: return 0, '10.0.100 [C:\\dotnet\\sdk]'
                if str(cmd[0]).endswith('clang') or 'clang' in str(cmd[0]): return 0, 'clang version 20.1.0'
                return 0, 'Apple metal version 32023.850'

            base_patches = [
                mock.patch.object(doctor.tc, 'WINDOWS', True),
                mock.patch.object(doctor, '_spec_ok', return_value=True),
                mock.patch.object(doctor.tc, 'dotnet', return_value=fake_tool),
                mock.patch.object(doctor.tc, 'llvm_tool', side_effect=lambda n: root / n),
                mock.patch.object(doctor.tc, 'xlate_exe', return_value=xl),
                mock.patch.object(doctor.tc, 'nx_extract_exe', return_value=nx),
                mock.patch.object(doctor.tc, 'tool_on_path', return_value=fake_tool),
                mock.patch.object(doctor.tc, 'std_font', return_value=font),
                mock.patch.object(doctor.tc, 'ios_sdk', return_value=None),
                mock.patch.object(doctor, 'run', side_effect=fake_run),
            ]
            with mock.patch.object(doctor.tc, 'metal_tool', return_value=None):
                for p in base_patches: p.start()
                try:
                    rows = doctor.checks()
                finally:
                    for p in reversed(base_patches): p.stop()
            metal_rows = [r for r in rows if 'Metal compiler' in r['name']]
            self.assertEqual(len(metal_rows), 1)
            self.assertEqual(metal_rows[0]['name'], 'Metal compiler')
            self.assertTrue(metal_rows[0]['required'])
            self.assertFalse(metal_rows[0]['ok'])
            bad = [r for r in rows if r['required'] and not r['ok']]
            self.assertEqual([r['name'] for r in bad], ['iPhoneOS SDK 26+', 'Metal compiler'])

            # Partial failure: only iphoneos present -> macosx missing in detail
            def only_ios(sdk, name):
                if sdk == 'iphoneos': return ios_m if name == 'metal' else ios_ml
                return None
            with mock.patch.object(doctor.tc, 'metal_tool', side_effect=only_ios):
                for p in base_patches: p.start()
                try:
                    rows = doctor.checks()
                finally:
                    for p in reversed(base_patches): p.stop()
            m_row = next(r for r in rows if r['name'] == 'Metal compiler')
            self.assertFalse(m_row['ok'])
            self.assertIn('macosx', m_row['detail'])

            # Partial failure: only macosx present -> iphoneos missing in detail
            def only_mac(sdk, name):
                if sdk == 'macosx': return mac_m if name == 'metal' else mac_ml
                return None
            with mock.patch.object(doctor.tc, 'metal_tool', side_effect=only_mac):
                for p in base_patches: p.start()
                try:
                    rows = doctor.checks()
                finally:
                    for p in reversed(base_patches): p.stop()
            m_row = next(r for r in rows if r['name'] == 'Metal compiler')
            self.assertFalse(m_row['ok'])
            self.assertIn('iphoneos', m_row['detail'])

            # Both present -> passes
            def both_metal(sdk, name):
                if sdk == 'iphoneos': return ios_m if name == 'metal' else ios_ml
                return mac_m if name == 'metal' else mac_ml
            with mock.patch.object(doctor.tc, 'metal_tool', side_effect=both_metal):
                for p in base_patches: p.start()
                try:
                    rows = doctor.checks()
                finally:
                    for p in reversed(base_patches): p.stop()
            m_row = next(r for r in rows if r['name'] == 'Metal compiler')
            self.assertTrue(m_row['ok'])

    def test_doctor_gui_guidance_is_plain_language(self):
        import doctor
        rows = doctor.checks()
        by_name = {r['name']: r for r in rows}
        for r in rows:
            self.assertIn('label', r)
            self.assertIn('gui_how', r)
            gui_how = r['gui_how']
            for forbidden in ('pip install', 'dotnet build', 'extract_xip.py', 'ios_sdk', 'metal_tools', 'spirv_cross_dir', 'zstd_dir', 'STD_FONT'):
                self.assertNotIn(forbidden, gui_how, f'{r["name"]} leaked CLI/config token {forbidden!r} in gui_how: {gui_how!r}')
        self.assertIn('Install missing', by_name['python module lz4.block']['gui_how'])
        self.assertIn('Install missing', by_name['.NET SDK 10']['gui_how'])
        self.assertIn('Extract Xcode.xip…', by_name['iPhoneOS SDK 26+']['gui_how'])
        self.assertIn('automatically', by_name['shader translator (dmsh_xlate)']['gui_how'])
        self.assertIn('automatically', by_name['package extractor (nx_extract)']['gui_how'])

    def test_doctor_cli_handles_toolchain_config_error(self):
        import io, json, doctor
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / 'toolchain.json'
            cfg.write_text('{"metal_tools": "C:\\Program Files\\Metal"}\n', encoding='utf-8')
            old_cfg, old_cache = toolchain.CONFIG, toolchain._CFG_CACHE
            try:
                toolchain.CONFIG = cfg
                toolchain._CFG_CACHE = (None, None, None, {})
                out, err = io.StringIO(), io.StringIO()
                with mock.patch.object(sys, 'argv', ['doctor.py', '--json']), \
                     mock.patch.object(sys, 'stdout', out), mock.patch.object(sys, 'stderr', err):
                    rc = doctor.main()
                self.assertEqual(rc, 1)
                parsed = json.loads(out.getvalue())
                self.assertEqual(len(parsed), 1)
                self.assertFalse(parsed[0]['ok'])
                self.assertTrue(parsed[0]['required'])
                self.assertIn('line 1', parsed[0]['detail'])
                self.assertIn('backslash', parsed[0]['detail'].lower())

                out2, err2 = io.StringIO(), io.StringIO()
                with mock.patch.object(sys, 'argv', ['doctor.py']), \
                     mock.patch.object(sys, 'stdout', out2), mock.patch.object(sys, 'stderr', err2):
                    rc2 = doctor.main()
                self.assertEqual(rc2, 1)
                self.assertIn('[RED]', err2.getvalue())
                self.assertIn('line 1', err2.getvalue())
            finally:
                toolchain.CONFIG = old_cfg
                toolchain._CFG_CACHE = old_cache

    def test_gui_doctor_handles_config_error_and_base_exception_without_hanging(self):
        import importlib.util, queue
        from importlib.machinery import SourceFileLoader
        import doctor
        loader = SourceFileLoader('_nxw_gui_doc_mod', str(WIN / 'gui.pyw'))
        spec = importlib.util.spec_from_loader('_nxw_gui_doc_mod', loader)
        assert spec is not None
        gui = importlib.util.module_from_spec(spec)
        loader.exec_module(gui)

        class FakeText:
            def __init__(self): self.chunks = []
            def winfo_exists(self): return True
            def configure(self, **_kw): pass
            def delete(self, *_a): self.chunks.clear()
            def insert(self, _idx, text, _tag=None): self.chunks.append(text)
            def text(self): return ''.join(self.chunks)

        class FakeApp:
            def __init__(self):
                self.q = queue.Queue()
                self.doctor_results = None
                self._doctor_box = FakeText()
                self.details = False
                self.pills = []
                self.logs = []
            def _pill(self, text, color): self.pills.append((text, color))
            def _write(self, text, tag=None): self.logs.append(text)
            def _toggle_details(self): self.details = not self.details
            _doctor = gui.App._doctor
            _doctor_done = gui.App._doctor_done
            _render_doctor_dialog = gui.App._render_doctor_dialog

        # 1. Invalid win/toolchain.json posts actionable error instead of hanging
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / 'toolchain.json'
            cfg.write_text('{"ios_sdk": "C:\\Users\\bad\\iPhoneOS.sdk"}\n', encoding='utf-8')
            old_cfg, old_cache = toolchain.CONFIG, toolchain._CFG_CACHE
            try:
                toolchain.CONFIG = cfg
                toolchain._CFG_CACHE = (None, None, None, {})
                app = FakeApp()
                app._doctor()
                kind, rows = app.q.get(timeout=2)
                self.assertEqual(kind, 'doctor')
                app._doctor_done(rows)
                self.assertEqual(app.pills[-1][0], 'Toolchain config error')
                dialog_text = app._doctor_box.text()
                self.assertIn('win/toolchain.json', dialog_text)
                self.assertIn('line 1', dialog_text)
                self.assertIn('column', dialog_text)
                self.assertIn('backslash', dialog_text.lower())
                log_text = ''.join(app.logs)
                self.assertNotIn('python win\\doctor.py', log_text)
                self.assertIn('line 1', log_text)
            finally:
                toolchain.CONFIG = old_cfg
                toolchain._CFG_CACHE = old_cache

        # 2. Even a SystemExit inside doctor.checks() still posts a doctor result
        app2 = FakeApp()
        with mock.patch.object(doctor, 'checks', side_effect=SystemExit('unexpected exit')):
            app2._doctor()
        kind2, rows2 = app2.q.get(timeout=2)
        self.assertEqual(kind2, 'doctor')
        self.assertEqual(len(rows2), 1)
        self.assertFalse(rows2[0]['ok'])
        self.assertIn('unexpected exit', rows2[0]['detail'])

        # 3. Missing Apple tools render label and gui_how cleanly
        app3 = FakeApp()
        app3._doctor_done([
            {'name': 'iPhoneOS SDK 26+', 'label': 'iPhoneOS SDK 26+ (from Xcode)', 'ok': False,
             'detail': 'not found', 'how': 'python win/sdk/extract_xip.py <Xcode.xip>',
             'gui_how': 'Download Xcode 26 or 27 (.xip) and click "Extract Xcode.xip…".', 'required': True},
            {'name': 'Metal compiler', 'label': 'Metal Developer Tools for Windows', 'ok': False,
             'detail': 'not found', 'how': 'raw cli',
             'gui_how': 'Install Metal Developer Tools for Windows, then click "Re-check".', 'required': True},
        ])
        self.assertEqual(app3.pills[-1][0], '2 tools missing')
        dialog3 = app3._doctor_box.text()
        log3 = ''.join(app3.logs)
        self.assertIn('iPhoneOS SDK 26+ (from Xcode)', dialog3)
        self.assertIn('Extract Xcode.xip…', dialog3)
        self.assertNotIn('extract_xip.py', dialog3)
        self.assertNotIn('extract_xip.py', log3)
        self.assertNotIn('python win\\doctor.py', log3)

    def test_doctor_structured_action_fields_and_json_compat(self):
        import doctor, json
        rows = doctor.checks()
        by_name = {r['name']: r for r in rows}
        for r in rows:
            for key in ('name', 'ok', 'detail', 'how', 'required'):
                self.assertIn(key, r)
        self.assertEqual(by_name['iPhoneOS SDK 26+'].get('action_kind'), 'extract_xip')
        self.assertTrue(by_name['iPhoneOS SDK 26+'].get('url', '').startswith('https://'))
        self.assertEqual(by_name['Metal compiler'].get('action_kind'), 'url')
        self.assertTrue(by_name['Metal compiler'].get('url', '').startswith('https://'))
        self.assertEqual(by_name['.NET SDK 10'].get('action_kind'), 'setup')
        self.assertEqual(by_name['LLVM clang (20+)'].get('action_kind'), 'setup')
        self.assertEqual(by_name['spirv-cross'].get('action_kind'), 'setup')
        self.assertEqual(by_name['python module lz4.block'].get('action_kind'), 'setup')
        proc = subprocess.run([sys.executable, str(WIN / 'doctor.py'), '--json'], capture_output=True, text=True)
        self.assertIn(proc.returncode, (0, 1))
        parsed = json.loads(proc.stdout)
        self.assertIsInstance(parsed, list)
        self.assertEqual(len(parsed), len(rows))

    def test_gui_build_cli_args(self):
        import importlib.util, json
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader('_nxw_gui_mod', str(WIN / 'gui.pyw'))
        spec = importlib.util.spec_from_loader('_nxw_gui_mod', loader)
        assert spec is not None
        gui = importlib.util.module_from_spec(spec)
        loader.exec_module(gui)
        cmd = gui.build_cli_args(
            'D:/Games/Test', keys='D:/keys/prod.keys', out='D:/out.ipa', split=True, iml=False,
            app_name='My Game', lang='ja', bundle_id='org.me.game', show_fps=False,
            icon='D:/icon.png', mods_dir='D:/Games/Test/mods', pso_ios_min='26.0', clean_obj=True,
            build_root='D:/NXBuilds', shader_files=True, aoc_dir='D:/DLC', program='1', package='v327680',
        )
        for tok in ('-k', 'D:/keys/prod.keys', '-o', 'D:/out.ipa', '--romfs', 'separate',
                    '--shader-files', '--no-entitlements', '--app-name', 'My Game', '-l', 'ja',
                    '--bundle-id', 'org.me.game', '--no-show-fps', '--icon', 'D:/icon.png',
                    '--mods', 'D:/Games/Test/mods', '--pso-ios-min', '26.0', '--build-root', 'D:/NXBuilds',
                    '--aoc-dir', 'D:/DLC', '--program', '1', '-p', 'v327680', '--clean-obj'):
            self.assertIn(tok, cmd)
        self.assertNotIn('--mods-list', cmd)
        cmd_sel = gui.build_cli_args('D:/Games/Test', mods_dir='D:/Games/Test/mods', mods_selected=['b', 'a'])
        idx = cmd_sel.index('--mods-list')
        self.assertEqual(json.loads(cmd_sel[idx + 1]), ['b', 'a'])
        cap = gui.parse_capture_ipa(
            '[RED] this game compiles shaders only at run time; capture them on your iPhone: '
            '1) Sideload C:\\Users\\Sam\\Documents\\Well Dweller\\WellDweller-capture.ipa and run until the title screen, wait a minute. '
            '2) Copy "On My iPhone > Well Dweller (capture) > gl_capture" to C:\\Users\\Sam\\Documents\\Well Dweller. 3) Run the build again.'
        )
        self.assertEqual(cap, (
            r'C:\Users\Sam\Documents\Well Dweller\WellDweller-capture.ipa',
            'On My iPhone > Well Dweller (capture) > gl_capture',
            r'C:\Users\Sam\Documents\Well Dweller',
        ))
        self.assertIsNone(gui.parse_capture_ipa('[RED] unrelated failure'))

    def test_gui_log_pump_batching_and_cap(self):
        import importlib.util, queue
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader('_nxw_gui_pump_mod', str(WIN / 'gui.pyw'))
        spec = importlib.util.spec_from_loader('_nxw_gui_pump_mod', loader)
        assert spec is not None
        gui = importlib.util.module_from_spec(spec)
        loader.exec_module(gui)

        self.assertEqual(gui.MAX_LOG_LINES, 2000)
        self.assertEqual(gui.PUMP_MAX_ITEMS, 500)

        class FakeText:
            def __init__(self):
                self.state = 'disabled'
                self.text = ''
                self.configure_states = []
                self.insert_calls = []
                self.delete_calls = []
                self.see_calls = []

            def configure(self, **kw):
                if 'state' in kw:
                    self.state = kw['state']
                    self.configure_states.append(self.state)

            def insert(self, index, text, tag=None):
                assert self.state == 'normal', 'insert called while disabled'
                assert index == 'end'
                self.text += text
                self.insert_calls.append((text, tag))

            def index(self, spec_str):
                assert spec_str == 'end-1c'
                parts = self.text.split('\n')
                return f'{len(parts)}.{len(parts[-1])}'

            def delete(self, start, end):
                assert self.state == 'normal', 'delete called while disabled'
                self.delete_calls.append((start, end))
                if start == '1.0' and end == 'end':
                    self.text = ''
                elif start == '1.0' and end.endswith('.0'):
                    drop = int(end.split('.')[0]) - 1
                    self.text = '\n'.join(self.text.split('\n')[drop:])
                else:
                    raise AssertionError(f'unexpected delete({start!r}, {end!r})')

            def see(self, index):
                assert self.state == 'normal', 'see called while disabled'
                self.see_calls.append(index)

            def reset_counts(self):
                self.configure_states.clear()
                self.insert_calls.clear()
                self.delete_calls.clear()
                self.see_calls.clear()

            def line_count(self):
                parts = self.text.split('\n')
                return len(parts) - (1 if parts[-1] == '' else 0)

        class FakeBtn:
            def set(self, *a, **kw): pass

        def make_app():
            app = gui.App.__new__(gui.App)
            app.log = FakeText()
            app.q = queue.Queue()
            app.proc = object()
            app.cap_info = None
            app.warn = []
            app.stages = []
            app.n = 1
            app.btn = FakeBtn()
            app._log_buf = []
            app._log_batching = False
            app._after_calls = []
            app.after = lambda ms, fn: app._after_calls.append((ms, fn))
            return app

        # 1. 1,000-line burst: bounded by PUMP_MAX_ITEMS, 1 see('end') and 1 normal/disabled pair per tick
        app = make_app()
        for i in range(1000):
            app.q.put(('line', f'line {i}'))
        app._pump()
        self.assertEqual(app.q.qsize(), 500)
        self.assertEqual(app.log.line_count(), 500)
        self.assertEqual(app.log.see_calls, ['end'])
        self.assertEqual(app.log.configure_states, ['normal', 'disabled'])
        self.assertEqual(len(app.log.insert_calls), 1)
        self.assertEqual(app._after_calls[-1][0], 16)

        app.log.reset_counts()
        app._pump()
        self.assertEqual(app.q.qsize(), 0)
        self.assertEqual(app.log.line_count(), 1000)
        self.assertEqual(app.log.see_calls, ['end'])
        self.assertEqual(app.log.configure_states, ['normal', 'disabled'])
        self.assertEqual(len(app.log.insert_calls), 1)
        self.assertEqual(app._after_calls[-1][0], 16)

        # Empty tick does not touch self.log and reschedules at 80 ms
        app.log.reset_counts()
        app._pump()
        self.assertEqual(app.log.see_calls, [])
        self.assertEqual(app.log.configure_states, [])
        self.assertEqual(app.log.insert_calls, [])
        self.assertEqual(app._after_calls[-1][0], 80)

        # 2. Tag boundaries preserved (adjacent equal tags coalesced, distinct tags kept separate)
        app = make_app()
        app.q.put(('line', 'plain 1'))
        app.q.put(('line', 'plain 2'))
        app.q.put(('line', '[RED] err 1'))
        app.q.put(('line', 'Error: err 2'))
        app.q.put(('ev', {'ev': 'stage_end', 'name': 'rewrite', 'elapsed': 3, 'summary': 'ok', 'ok': True, 'k': 1}))
        app._pump()
        self.assertEqual(app.log.insert_calls, [
            ('plain 1\nplain 2\n', None),
            ('[RED] err 1\nError: err 2\n', 'red'),
            ('✓  rewrite', 'ok'),
            ('   3 s · ok\n', 'dim'),
        ])
        self.assertEqual(app.log.see_calls, ['end'])
        self.assertEqual(app.log.configure_states, ['normal', 'disabled'])

        # 3. Line cap trims oldest lines to MAX_LOG_LINES while preserving self.warn and self.cap_info
        app = make_app()
        cap_line = (
            '[RED] this game compiles shaders only at run time; capture them on your iPhone: '
            '1) Sideload C:\\Games\\Demo\\Demo-capture.ipa and run until the title screen, wait a minute. '
            '2) Copy "On My iPhone > Demo (capture) > gl_capture" to C:\\Games\\Demo. 3) Run the build again.'
        )
        app.q.put(('line', cap_line))
        app.q.put(('line', 'Error: early warning'))
        for i in range(2300):
            app.q.put(('line', f'build line {i}'))
        while not app.q.empty():
            app._pump()
        self.assertEqual(app.log.line_count(), gui.MAX_LOG_LINES)
        kept = app.log.text.splitlines()
        self.assertEqual(kept[0], 'build line 300')
        self.assertEqual(kept[-1], 'build line 2299')
        self.assertEqual(app.cap_info, (
            r'C:\Games\Demo\Demo-capture.ipa',
            'On My iPhone > Demo (capture) > gl_capture',
            r'C:\Games\Demo',
        ))
        self.assertIn(cap_line, app.warn)
        self.assertIn('Error: early warning', app.warn)

        # 4. _clear_log clears buffered writes and _write outside _pump flushes immediately
        app = make_app()
        app._write('immediate\n', 'dim')
        self.assertEqual(app.log.text, 'immediate\n')
        self.assertEqual(app.log.state, 'disabled')
        self.assertEqual(app.log.see_calls, ['end'])

        app.log.reset_counts()
        app._log_batching = True
        app._write('buffered before clear\n', None)
        self.assertEqual(app.log.insert_calls, [])
        app._clear_log()
        app._log_batching = False
        app._flush_log()
        self.assertEqual(app.log.text, '')
        self.assertEqual(app.log.insert_calls, [])
        self.assertEqual(app.log.state, 'disabled')

        # 5. Exception during _pump still flushes buffered output and disables self.log
        app = make_app()
        app.q.put(('line', 'before boom'))
        app.q.put(('ev', None))   # triggers AttributeError in _event
        with self.assertRaises(AttributeError):
            app._pump()
        self.assertFalse(app._log_batching)
        self.assertEqual(app.log.state, 'disabled')
        self.assertEqual(app.log.text, 'before boom\n')

    def test_gui_palette_wcag_aa_contrast(self):
        import importlib.util
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader('_nxw_gui_palette_mod', str(WIN / 'gui.pyw'))
        spec = importlib.util.spec_from_loader('_nxw_gui_palette_mod', loader)
        assert spec is not None
        gui = importlib.util.module_from_spec(spec)
        loader.exec_module(gui)

        def to_rgb(color):
            if isinstance(color, tuple):
                return color
            h = color.lstrip('#')
            return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))

        def luminance(color):
            def channel(c):
                s = c / 255.0
                return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4
            r, g, b = to_rgb(color)
            return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)

        def contrast(c1, c2):
            l1, l2 = sorted((luminance(c1), luminance(c2)), reverse=True)
            return (l1 + 0.05) / (l2 + 0.05)

        text_pairs = [
            # FAINT across all 7 dark surfaces
            ('FAINT on FIELD_HI', gui.FAINT, gui.FIELD_HI),
            ('FAINT on FIELD', gui.FAINT, gui.FIELD),
            ('FAINT on RES_BG', gui.FAINT, gui.RES_BG),
            ('FAINT on ERR_BG', gui.FAINT, gui.ERR_BG),
            ('FAINT on DROP_BG', gui.FAINT, gui.DROP_BG),
            ('FAINT on CAP_BG', gui.FAINT, gui.CAP_BG),
            ('FAINT on CARD', gui.FAINT, gui.CARD),
            ('FAINT on LOG_BG', gui.FAINT, gui.LOG_BG),
            # BuildButton white text across all 4 gradient stops + running track
            ('#ffffff on GRAD[0]', '#ffffff', gui.GRAD[0]),
            ('#ffffff on GRAD[1]', '#ffffff', gui.GRAD[1]),
            ('#ffffff on GRAD_HI[0]', '#ffffff', gui.GRAD_HI[0]),
            ('#ffffff on GRAD_HI[1]', '#ffffff', gui.GRAD_HI[1]),
            ('#ffffff on FIELD', '#ffffff', gui.FIELD),
            # _browse primary button and combobox selection
            ('TEXT on PINK_LO', gui.TEXT, gui.PINK_LO),
            ('TEXT on PINK_ACT', gui.TEXT, gui.PINK_ACT),
            ('#ffffff on PINK_LO', '#ffffff', gui.PINK_LO),
            # Existing passing pairs (regression guard)
            ('TEXT on BG', gui.TEXT, gui.BG),
            ('TEXT on CARD', gui.TEXT, gui.CARD),
            ('TEXT on FIELD', gui.TEXT, gui.FIELD),
            ('TEXT on FIELD_HI', gui.TEXT, gui.FIELD_HI),
            ('TEXT on RES_BG', gui.TEXT, gui.RES_BG),
            ('TEXT on ERR_BG', gui.TEXT, gui.ERR_BG),
            ('TEXT on ERR_BG_HI', gui.TEXT, gui.ERR_BG_HI),
            ('TEXT on CAP_BG', gui.TEXT, gui.CAP_BG),
            ('TEXT on DROP_BG', gui.TEXT, gui.DROP_BG),
            ('MUTED on BG', gui.MUTED, gui.BG),
            ('MUTED on CARD', gui.MUTED, gui.CARD),
            ('MUTED on FIELD', gui.MUTED, gui.FIELD),
            ('MUTED on RES_BG', gui.MUTED, gui.RES_BG),
            ('MUTED on ERR_BG', gui.MUTED, gui.ERR_BG),
            ('MUTED on CAP_BG', gui.MUTED, gui.CAP_BG),
            ('OK on CARD', gui.OK, gui.CARD),
            ('OK on FIELD', gui.OK, gui.FIELD),
            ('OK on RES_BG', gui.OK, gui.RES_BG),
            ('OK on LOG_BG', gui.OK, gui.LOG_BG),
            ('WARN on BG', gui.WARN, gui.BG),
            ('WARN on CARD', gui.WARN, gui.CARD),
            ('WARN on FIELD', gui.WARN, gui.FIELD),
            ('WARN on RES_BG', gui.WARN, gui.RES_BG),
            ('WARN on LOG_BG', gui.WARN, gui.LOG_BG),
            ('BAD on BG', gui.BAD, gui.BG),
            ('BAD on CARD', gui.BAD, gui.CARD),
            ('BAD on FIELD', gui.BAD, gui.FIELD),
            ('BAD on ERR_BG', gui.BAD, gui.ERR_BG),
            ('BAD on PINK_DEEP', gui.BAD, gui.PINK_DEEP),
            ('BAD on LOG_BG', gui.BAD, gui.LOG_BG),
            ('PINK on BG', gui.PINK, gui.BG),
            ('PINK on CARD', gui.PINK, gui.CARD),
            ('PINK on CAP_BG', gui.PINK, gui.CAP_BG),
            ('PINK on PINK_DEEP', gui.PINK, gui.PINK_DEEP),
            ('PINK_HI on BG', gui.PINK_HI, gui.BG),
            ('PINK_HI on CARD', gui.PINK_HI, gui.CARD),
            ('PINK_HI on PINK_DEEP', gui.PINK_HI, gui.PINK_DEEP),
            ('PINK_HI on LOG_BG', gui.PINK_HI, gui.LOG_BG),
            # Pre-build compatibility warning banner & freshness badges
            ('WARN on WARN_BG', gui.WARN, gui.WARN_BG),
            ('WARN on BG', gui.WARN, gui.BG),
            ('WARN on CARD', gui.WARN, gui.CARD),
            ('TEXT on WARN_BG', gui.TEXT, gui.WARN_BG),
            ('MUTED on WARN_BG', gui.MUTED, gui.WARN_BG),
            ('FAINT on WARN_BG', gui.FAINT, gui.WARN_BG),
            ('PINK on WARN_BG', gui.PINK, gui.WARN_BG),
            ('PINK_HI on WARN_BG', gui.PINK_HI, gui.WARN_BG),
            ('TEXT on WARN_LO', gui.TEXT, gui.WARN_LO),
            ('TEXT on WARN_ACT', gui.TEXT, gui.WARN_ACT),
            ('INFO on CARD', gui.INFO, gui.CARD),
            ('INFO on BG', gui.INFO, gui.BG),
        ]
        for name, fg, bg in text_pairs:
            ratio = contrast(fg, bg)
            self.assertGreaterEqual(ratio, 4.5, f'{name} contrast {ratio:.2f}:1 < 4.5:1')

        nontext_pairs = [
            ('BORDER on FIELD', gui.BORDER, gui.FIELD),
            ('BORDER on CARD', gui.BORDER, gui.CARD),
            ('BORDER on BG', gui.BORDER, gui.BG),
            ('FOCUS_COLOR on BG', gui.FOCUS_COLOR, gui.BG),
            ('GRAD[0] on BG', gui.GRAD[0], gui.BG),
            ('GRAD[1] on BG', gui.GRAD[1], gui.BG),
            ('GRAD_HI[0] on BG', gui.GRAD_HI[0], gui.BG),
            ('GRAD_HI[1] on BG', gui.GRAD_HI[1], gui.BG),
            ('SCROLL_THUMB on BG', gui.SCROLL_THUMB, gui.BG),
            ('SCROLL_ARROW on SCROLL_THUMB', gui.SCROLL_ARROW, gui.SCROLL_THUMB),
            ('DROP_OUTLINE on CARD', gui.DROP_OUTLINE, gui.CARD),
            ('RES_OUTLINE on BG', gui.RES_OUTLINE, gui.BG),
            ('ERR_OUTLINE on BG', gui.ERR_OUTLINE, gui.BG),
            ('Choice radio ring (FAINT) on FIELD', gui.FAINT, gui.FIELD),
            ('GRAD[0] on FIELD', gui.GRAD[0], gui.FIELD),
            ('GRAD[1] on FIELD', gui.GRAD[1], gui.FIELD),
            ('WARN_OUTLINE on BG', gui.WARN_OUTLINE, gui.BG),
            ('WARN_OUTLINE on WARN_BG', gui.WARN_OUTLINE, gui.WARN_BG),
        ]
        for name, fg, bg in nontext_pairs:
            ratio = contrast(fg, bg)
            self.assertGreaterEqual(ratio, 3.0, f'{name} contrast {ratio:.2f}:1 < 3.0:1')

    def test_build_button_focus_ring_inset_geometry(self):
        import importlib.util
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader('_nxw_gui_btn_mod', str(WIN / 'gui.pyw'))
        spec = importlib.util.spec_from_loader('_nxw_gui_btn_mod', loader)
        assert spec is not None
        gui = importlib.util.module_from_spec(spec)
        loader.exec_module(gui)

        pad = gui.BuildButton.PAD
        height = gui.BuildButton.H
        self.assertEqual(height - 2 * pad, 52, 'BuildButton pill height should remain 52px')
        self.assertGreaterEqual(pad - gui.FOCUS_THICKNESS, 2, 'BuildButton pill inset must exceed FOCUS_THICKNESS by at least 2px')

        class FakeBuildButton:
            PAD = gui.BuildButton.PAD
            H = gui.BuildButton.H
            _pill = gui.BuildButton._pill
            draw = gui.BuildButton.draw

            def __init__(self, width, state='ready', hover=False, focused=True, frac=0.5):
                self._w = width
                self.state = state
                self.hover = hover
                self.focused = focused
                self.frac = frac
                self.label = 'Build IPA'
                self.shapes = []

            def delete(self, _tag):
                self.shapes.clear()

            def winfo_width(self):
                return self._w

            def create_polygon(self, pts, **kw):
                xs, ys = pts[0::2], pts[1::2]
                self.shapes.append(('polygon', (min(xs), min(ys), max(xs), max(ys)), kw))

            def create_oval(self, x0, y0, x1, y1, **kw):
                self.shapes.append(('oval', (x0, y0, x1, y1), kw))

            def create_rectangle(self, x0, y0, x1, y1, **kw):
                self.shapes.append(('rect', (x0, y0, x1, y1), kw))

            def create_text(self, *_args, **_kw):
                pass

        # Narrow widths must return safely without drawing inverted coordinates
        for narrow in (0, 9, 2 * pad + 3):
            btn = FakeBuildButton(narrow, state='ready', focused=True)
            btn.draw()
            self.assertEqual(btn.shapes, [], f'narrow width {narrow} should skip drawing')

        w = 400
        for state, hover, frac in (
            ('ready', False, 0.0),
            ('ready', True, 0.0),
            ('done', False, 1.0),
            ('disabled', False, 0.0),
            ('running', False, 0.45),
        ):
            btn = FakeBuildButton(w, state=state, hover=hover, focused=True, frac=frac)
            btn.draw()
            ring_shapes = [
                (kind, bbox, kw) for kind, bbox, kw in btn.shapes
                if kw.get('outline') == gui.FOCUS_COLOR and kw.get('width') == gui.FOCUS_THICKNESS
            ]
            self.assertEqual(len(ring_shapes), 1, f'{state} should draw one focus ring')
            _, (rx0, ry0, rx1, ry1), _ = ring_shapes[0]
            half_ring = gui.FOCUS_THICKNESS / 2.0
            inner_left = rx0 + half_ring
            inner_top = ry0 + half_ring
            inner_right = rx1 - half_ring
            inner_bottom = ry1 - half_ring

            pill_shapes = [
                (kind, bbox, kw) for kind, bbox, kw in btn.shapes
                if not (kw.get('outline') == gui.FOCUS_COLOR and kw.get('width') == gui.FOCUS_THICKNESS)
            ]
            self.assertTrue(pill_shapes, f'{state} should draw pill/track geometry')
            for kind, (x0, y0, x1, y1), _ in pill_shapes:
                self.assertLessEqual(x0, x1, f'{state} {kind} has inverted x coords')
                self.assertLessEqual(y0, y1, f'{state} {kind} has inverted y coords')
                self.assertGreaterEqual(x0 - inner_left, 2.0, f'{state} {kind} left gap < 2px')
                self.assertGreaterEqual(y0 - inner_top, 2.0, f'{state} {kind} top gap < 2px')
                self.assertGreaterEqual(inner_right - x1, 2.0, f'{state} {kind} right gap < 2px')
                self.assertGreaterEqual(inner_bottom - y1, 2.0, f'{state} {kind} bottom gap < 2px')

    def _load_gui_mod(self, name='_nxw_gui_helpers_mod'):
        import importlib.util
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader(name, str(WIN / 'gui.pyw'))
        spec = importlib.util.spec_from_loader(name, loader)
        assert spec is not None
        gui = importlib.util.module_from_spec(spec)
        loader.exec_module(gui)
        return gui

    def test_gui_select_root_error(self):
        gui = self._load_gui_mod('_nxw_gui_select_err')
        # Prefers the first [RED] line over later [RED] lines and over generic Error lines
        self.assertEqual(
            gui.select_root_error(
                ['[RED] prod.keys has no master_key_12', '[RED] trailing wrapper summary'],
                ['RuntimeError: stage failed', 'BuildError: exited 1'],
            ),
            'prod.keys has no master_key_12',
        )
        # Falls back to the first generic Error line when there are no [RED] lines
        self.assertEqual(
            gui.select_root_error([], ['  ', 'BuildError: NSZ / XCZ files need the nsz tool', 'Error: exit 1']),
            'BuildError: NSZ / XCZ files need the nsz tool',
        )
        # Returns fallback when both lists are empty
        self.assertEqual(gui.select_root_error([], [], fallback='Builder exit 1'), 'Builder exit 1')
        self.assertEqual(gui.select_root_error([], []), '')

    def test_gui_resolve_logs_dir(self):
        gui = self._load_gui_mod('_nxw_gui_resolve_logs')
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            game_dir = root / 'GameFolder'
            game_dir.mkdir()
            tid = '010015100B514000'
            build_dir = root / 'CustomWork'
            build_dir.mkdir()

            # Neither logs dir exists yet -> falls back to existing parent build_dir
            self.assertEqual(gui.resolve_logs_dir(build_dir=build_dir, game_dir=game_dir, title_id=tid), build_dir)

            # Fallback to <game_dir>/<title_id>_build/logs when build_dir has no logs/
            tid_logs = game_dir / f'{tid}_build' / 'logs'
            tid_logs.mkdir(parents=True)
            self.assertEqual(gui.resolve_logs_dir(build_dir=build_dir, game_dir=game_dir, title_id=tid), tid_logs)

            # Prefers <build_dir>/logs when it exists
            bd_logs = build_dir / 'logs'
            bd_logs.mkdir()
            self.assertEqual(gui.resolve_logs_dir(build_dir=build_dir, game_dir=game_dir, title_id=tid), bd_logs)

            # Fails before creating build_dir or logs -> falls back to game_dir
            self.assertEqual(
                gui.resolve_logs_dir(build_dir=root / 'missing_build', game_dir=game_dir, title_id='0100000000000000'),
                game_dir,
            )

            # Nothing exists on disk -> None
            self.assertIsNone(
                gui.resolve_logs_dir(build_dir=root / 'nope', game_dir=root / 'also_nope', title_id=tid)
            )

    def test_gui_match_error_hint(self):
        gui = self._load_gui_mod('_nxw_gui_match_hint')
        h_nsz = gui.match_error_hint(
            'NSZ / XCZ files need the nsz tool in the current Python (python.exe: pip install nsz)'
        )
        self.assertIsNotNone(h_nsz)
        self.assertEqual(h_nsz['action'], 'install_nsz')

        h_keys = gui.match_error_hint(
            'game.nsp: prod.keys has no master_key_12 (master key 12): the keys are older than the game'
        )
        self.assertIsNotNone(h_keys)
        self.assertEqual(h_keys['action'], 'pick_keys')

        h_doc = gui.match_error_hint(
            'missing on this PC: Metal compiler (iphoneos) (python win/doctor.py lists them)'
        )
        self.assertIsNotNone(h_doc)
        self.assertEqual(h_doc['action'], 'open_doctor')

        self.assertIsNone(gui.match_error_hint('unexpected shader opcode 0x99'))
        self.assertIsNone(gui.match_error_hint(''))

    def test_gui_format_diagnostics(self):
        gui = self._load_gui_mod('_nxw_gui_format_diag')
        doc = [
            {'name': 'Python 3.12+', 'ok': True, 'detail': '3.14.0', 'required': True},
            {'name': 'Metal compiler (iphoneos)', 'ok': False, 'detail': 'not found', 'required': True},
            {'name': 'unicorn', 'ok': False, 'detail': '', 'required': False},
        ]
        txt = gui.format_diagnostics(
            root_error=r'Failed reading C:\Users\Alice\Games\Title\game.nsp',
            exit_code=1,
            stage='extract',
            doctor_results=doc,
            recent_lines=[
                'Game input  /home/alice/Games/Title',
                r'[RED] Failed reading C:\Users\Alice\Games\Title\game.nsp',
            ],
            logs_dir=r'C:\Users\Alice\Games\Title\010015100B514000_build\logs',
            home=r'C:\Users\Alice',
        )
        self.assertIn('Exit code: 1', txt)
        self.assertIn('Failing stage: extract', txt)
        self.assertIn('Toolchain:', txt)
        self.assertIn('[ok] Python 3.12+: 3.14.0', txt)
        self.assertIn('[MISSING] Metal compiler (iphoneos): not found', txt)
        self.assertIn('[missing (optional)] unicorn', txt)
        self.assertIn('Recent log lines:', txt)
        # Home paths redacted (both Windows and POSIX)
        self.assertNotIn('Alice', txt)
        self.assertNotIn('/home/alice', txt)
        self.assertIn('<HOME>', txt)
        self.assertIn('/home/<USER>', txt)

        # Empty doctor_results omits the Toolchain section instead of blocking
        txt_no_doc = gui.format_diagnostics(
            root_error='Builder exit 2',
            exit_code=2,
            stage='rewrite',
            doctor_results=[],
            recent_lines=['line 1'],
            home='/home/alice',
        )
        self.assertNotIn('Toolchain:', txt_no_doc)
        self.assertIn('Error: Builder exit 2', txt_no_doc)

    def test_gui_font_metric_sizing_formulas(self):
        import importlib.util
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader('_nxw_gui_sizing_mod', str(WIN / 'gui.pyw'))
        spec = importlib.util.spec_from_loader('_nxw_gui_sizing_mod', loader)
        assert spec is not None
        gui = importlib.util.module_from_spec(spec)
        loader.exec_module(gui)

        # Base 100% metrics typical of Segoe UI Variable at 96 DPI; scaled to 150% and 200%.
        scales = (1.0, 1.5, 2.0)

        # Ghost: width accommodates text + pill caps, height grows with line height
        ghost_dims = [gui.ghost_size(48 * s, 16 * s) for s in scales]
        self.assertEqual(ghost_dims[0][1], 32)
        self.assertGreater(ghost_dims[1][1], ghost_dims[0][1])
        self.assertGreater(ghost_dims[2][1], ghost_dims[1][1])
        for s, (w, h) in zip(scales, ghost_dims):
            self.assertGreaterEqual(w - h, int(48 * s))
            self.assertGreaterEqual(h, int(16 * s) + 14)

        # Badge & logo box_size: respects minimum box at 100%, expands cleanly at 150%/200%
        badge_dims = [gui.box_size(26 * s, 14 * s, min_w=32, min_h=32) for s in scales]
        self.assertEqual(badge_dims[0][1], 32)
        self.assertGreater(badge_dims[2][0], badge_dims[1][0])
        self.assertGreater(badge_dims[2][1], badge_dims[0][1])
        for s, (w, h) in zip(scales, badge_dims):
            self.assertGreaterEqual(w, int(26 * s) + 12)
            self.assertGreaterEqual(h, int(14 * s) + 10)

        logo_dims = [gui.box_size(28 * s, 26 * s, min_w=46, min_h=46, pad_x=16, pad_y=16, square=True) for s in scales]
        self.assertEqual(logo_dims[0], (46, 46))
        for s, (w, h) in zip(scales, logo_dims):
            self.assertEqual(w, h)
            self.assertGreaterEqual(w, int(28 * s) + 16)
            self.assertGreaterEqual(h, int(26 * s) + 16)
        self.assertGreater(logo_dims[2][0], logo_dims[1][0])

        # BuildButton height: preserves 58px at 100% and grows at 150%/200%
        btn_heights = [gui.build_button_height(23 * s) for s in scales]
        self.assertEqual(btn_heights[0], 58)
        self.assertGreater(btn_heights[1], btn_heights[0])
        self.assertGreater(btn_heights[2], btn_heights[1])
        for s, h in zip(scales, btn_heights):
            self.assertGreaterEqual(h, int(23 * s) + 24)

        # Status pill: resizes width and height to fit dot + measured text
        pill_dims = [gui.pill_size(110 * s, 15 * s) for s in scales]
        self.assertEqual(pill_dims[0][1], 30)
        for s, (w, h, dot_d, text_x) in zip(scales, pill_dims):
            self.assertGreaterEqual(dot_d, 8)
            self.assertGreater(text_x, 14 + dot_d)
            self.assertGreaterEqual(w, text_x + int(110 * s) + 14)
            self.assertGreaterEqual(h, int(15 * s) + 10)
        self.assertGreater(pill_dims[2][0], pill_dims[1][0])
        self.assertGreater(pill_dims[2][1], pill_dims[1][1])

        # Drop zone: computes non-overlapping vertical offsets and grows when text wraps
        drop_100 = gui.drop_metrics(600, 30, 320, 18, 340, 15)
        drop_150 = gui.drop_metrics(600, 45, 480, 27, 510, 22.5)
        drop_200 = gui.drop_metrics(600, 60, 640, 36, 680, 30)
        for dm in (drop_100, drop_150, drop_200):
            self.assertGreater(dm['title_y'], dm['circle_y2'])
            self.assertGreater(dm['sub_y'], dm['title_y'])
            self.assertGreater(dm['height'], dm['sub_y'])
        self.assertGreater(drop_150['height'], drop_100['height'])
        self.assertGreater(drop_200['height'], drop_150['height'])
        # Narrow container forces wrapping and increases height
        drop_narrow = gui.drop_metrics(300, 30, 320, 18, 340, 15)
        self.assertGreater(drop_narrow['height'], drop_100['height'])

        # Games.Treeview rowheight: preserves 39px at 100% and grows at 150%/200%
        row_heights = [gui.treeview_rowheight(18 * s) for s in scales]
        self.assertEqual(row_heights[0], 39)
        self.assertGreater(row_heights[1], row_heights[0])
        self.assertGreater(row_heights[2], row_heights[1])
        for s, rh in zip(scales, row_heights):
            self.assertGreaterEqual(rh, int(18 * s) + 16)

    def test_gui_mod_formatting_and_live_validation(self):
        import importlib.util, time, tkinter as tk
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader('_nxw_gui_mods_test', str(WIN / 'gui.pyw'))
        spec = importlib.util.spec_from_loader('_nxw_gui_mods_test', loader)
        assert spec is not None
        gui = importlib.util.module_from_spec(spec)
        loader.exec_module(gui)

        # Pure formatting checks
        txt, col = gui.format_prebuild_mods_status(True, '/no/such/dir', None, None)
        self.assertEqual(col, gui.WARN)
        self.assertIn('not found', txt)

        txt, col = gui.format_prebuild_mods_status(
            True, '/m', Path('/m'),
            {'patches': [Path('/m/a/exefs/x.pchtxt')], 'romfs': [], 'names': ['a'], 'misplaced_ips': [], 'issues': []},
        )
        self.assertNotEqual(col, gui.OK)
        self.assertIn('verified during build', txt)

        txt, col = gui.format_prebuild_mods_status(
            True, '/m', Path('/m'),
            {'patches': [], 'romfs': [], 'names': [], 'misplaced_ips': [Path('/m/a/x.ips')],
             'issues': [{'file': 'a/x.ips', 'mod': 'a', 'code': 'misplaced_ips', 'message': 'IPS file is outside an exefs/ subfolder; move it into exefs/ so it can load.'}]},
        )
        self.assertEqual(col, gui.WARN)
        self.assertIn('exefs/', txt)

        post_skip = gui.format_postbuild_mods_summary({
            'applied_files': 0, 'skipped_files': 1, 'partial_files': 0,
            'applied_patches': 0, 'skipped_patches': 1, 'romfs_dirs': 0,
            'items': [{'file': '60fps/patch.pchtxt', 'status': 'skipped', 'applied': 0, 'skipped': 1,
                       'reasons': [{'code': 'build_id_mismatch', 'message': 'wrong game version', 'count': 1}]}],
        })
        self.assertIsNotNone(post_skip)
        self.assertEqual(post_skip[1], gui.WARN)
        self.assertIn('0 code patch(es) applied', post_skip[0])
        self.assertIn('1 mod file(s) skipped', post_skip[0])
        self.assertIn('wrong game version', post_skip[0])

        # Live Tkinter App test when a display (or xvfb-run) is available
        try:
            probe = tk.Tk(); probe.destroy()
        except tk.TclError:
            return

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            bad_mods = root / 'bad_mods'
            (bad_mods / 'my_mod').mkdir(parents=True)
            (bad_mods / 'my_mod/aabbccdd.ips').write_bytes(b'PATCHEOF')
            good_mods = root / 'good_mods'
            (good_mods / 'my_mod/exefs').mkdir(parents=True)
            (good_mods / 'my_mod/exefs/aabbccdd.pchtxt').write_text('@nsobid-AABBCCDD\n@enabled\n00000100 1F2003D5\n', encoding='utf-8')
            fake_ipa = root / 'Game.ipa'; fake_ipa.write_bytes(b'PK')

            with mock.patch.object(gui, 'load_settings', return_value={}), \
                    mock.patch.object(gui, 'save_settings'), \
                    mock.patch.object(gui.App, '_doctor', lambda self: None), \
                    mock.patch.object(gui.App, '_updates', lambda self, silent=False: None):
                app = gui.App()
                try:
                    # Editing mods_var directly (without clicking Browse/Auto/Advanced) updates mods_lbl immediately
                    app.mods_var.set(str(bad_mods))
                    self.assertEqual(app.mods_lbl.cget('fg'), gui.WARN)
                    self.assertIn('exefs/', app.mods_lbl.cget('text'))

                    app.mods_var.set(str(good_mods))
                    self.assertNotEqual(app.mods_lbl.cget('fg'), gui.OK)
                    self.assertIn('verified during build', app.mods_lbl.cget('text'))

                    # Simulate completed build with skipped mods while details stays collapsed
                    if app.details:
                        app._toggle_details()
                    self.assertFalse(app.details)
                    app.current = {'name': 'Test Game', 'files': []}
                    app.started = time.time() - 5
                    app.warn = ['mod 60fps/patch.pchtxt: wrong game version']
                    app.out_ipa = str(fake_ipa)
                    app._event({
                        'ev': 'mods',
                        'applied_files': 0, 'skipped_files': 1, 'partial_files': 0,
                        'applied_patches': 0, 'skipped_patches': 1, 'romfs_dirs': 0,
                        'items': [{'file': '60fps/patch.pchtxt', 'status': 'skipped', 'applied': 0, 'skipped': 1,
                                   'reasons': [{'code': 'build_id_mismatch', 'message': 'wrong game version', 'count': 1}]}],
                    })
                    with mock.patch.object(app.library, 'finish'):
                        app._done(0)
                    self.assertFalse(app.details)
                    self.assertEqual(app.res_mods.winfo_manager(), 'pack')
                    self.assertIn('1 mod file(s) skipped', app.res_mods.cget('text'))
                    self.assertIn('wrong game version', app.res_mods.cget('text'))
                finally:
                    app.destroy()

    def test_love_shaders_reads_zbic_nso_via_canonical_loader(self):
        import love_shaders, zbic  # pyright: ignore[reportMissingImports]  # optional zbic package (installed in win-tests.yml)
        # Build a minimal valid ZBIC-compressed NSO0 (flag bit 7 + segment 0/1/2 compressed bits)
        seg0 = b'\x1f\x20\x03\xd5' * (0x1000 // 4)
        seg1 = b'not-a-love-game\0' + b'\0' * (0x1000 - 16)
        seg2 = b'\0' * 0x1000
        c0 = zbic.compress(seg0)
        c1 = zbic.compress(seg1)
        c2 = zbic.compress(seg2)
        hdr = bytearray(0x100)
        hdr[0:4] = b'NSO0'
        struct.pack_into('<I', hdr, 0x0c, (1 << 7) | 0b111)   # ZBIC + all 3 segments compressed
        fo0 = 0x100
        fo1 = fo0 + len(c0)
        fo2 = fo1 + len(c1)
        struct.pack_into('<III', hdr, 0x10, fo0, 0x0000, len(seg0))
        struct.pack_into('<III', hdr, 0x20, fo1, 0x1000, len(seg1))
        struct.pack_into('<III', hdr, 0x30, fo2, 0x2000, len(seg2))
        struct.pack_into('<III', hdr, 0x60, len(c0), len(c1), len(c2))
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'main'
            p.write_bytes(bytes(hdr) + c0 + c1 + c2)
            img = love_shaders.nso_image(p)
            self.assertEqual(len(img), 0x3000)
            self.assertIn(b'not-a-love-game', img)
            self.assertFalse(love_shaders.is_love(p))


class GuiAccessibility(unittest.TestCase):
    @staticmethod
    def _load_gui():
        import importlib.util
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader('_nxw_gui_a11y_mod', str(WIN / 'gui.pyw'))
        spec = importlib.util.spec_from_loader('_nxw_gui_a11y_mod', loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod

    def _make_app(self, gui, tmpdir):
        import tkinter as tk
        try:
            probe = tk.Tk()
            probe.destroy()
        except tk.TclError as exc:
            self.skipTest(f'Tk display unavailable: {exc}')
        state_dir = Path(tmpdir) / 'state'
        state_dir.mkdir(parents=True, exist_ok=True)
        patches = [
            mock.patch.object(gui, 'STATE', state_dir),
            mock.patch.object(gui, 'SETTINGS', state_dir / 'settings.json'),
            mock.patch.object(gui, 'load_settings', return_value={'check_updates': False}),
            mock.patch.object(gui, 'save_settings', lambda d: None),
            mock.patch.object(gui.App, '_doctor', lambda self: None),
            mock.patch.object(gui.App, '_updates', lambda self, automatic=False: None),
            mock.patch.object(gui.App, '_pump', lambda self: None),
            mock.patch.object(gui.App, '_tick', lambda self: None),
            mock.patch.object(gui, 'dark_title_bar', lambda w: None),
            mock.patch.object(gui, 'enable_file_drop', lambda w, cb: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        app = gui.App()
        self.addCleanup(lambda: app.winfo_exists() and app.destroy())
        app.geometry('640x480')
        app.update_idletasks()
        app.update()
        app._fit_all()
        app.update_idletasks()
        app.update()
        return app

    @staticmethod
    def _focus_chain(root, limit=200):
        chain = []
        w = root
        for _ in range(limit):
            nxt = w.tk_focusNext()
            if nxt is None or nxt in chain:
                break
            chain.append(nxt)
            w = nxt
        return chain

    def test_scroll_into_view_fraction_math(self):
        gui = self._load_gui()
        fn = gui.scroll_into_view_fraction
        # Content fits entirely in viewport -> no scroll
        self.assertIsNone(fn(100, 140, 400, 0.0, 1.0))
        self.assertIsNone(fn(100, 140, 0, 0.0, 0.5))
        # Already visible inside [0, 400] of 1000 -> no scroll
        self.assertIsNone(fn(100, 150, 1000, 0.0, 0.4, pad=16))
        # Below viewport [0, 400] of 1000 -> scrolls down with padding
        frac = fn(500, 550, 1000, 0.0, 0.4, pad=16)
        self.assertIsNotNone(frac)
        self.assertAlmostEqual(frac, (550 + 16 - 400) / 1000, places=6)
        # Above viewport [400, 800] of 1000 -> scrolls up with padding
        frac_up = fn(200, 240, 1000, 0.4, 0.8, pad=16)
        self.assertIsNotNone(frac_up)
        self.assertAlmostEqual(frac_up, (200 - 16) / 1000, places=6)
        # Widget taller than viewport -> aligns top of widget with viewport top
        frac_tall = fn(500, 980, 1000, 0.0, 0.4, pad=16)
        self.assertIsNotNone(frac_tall)
        self.assertAlmostEqual(frac_tall, (500 - 16) / 1000, places=6)
        # Clamped at top boundary -> already at 0.0 returns None
        self.assertIsNone(fn(4, 34, 1000, 0.0, 0.4, pad=16))
        # Clamped at bottom boundary -> already at 0.6 returns None
        self.assertIsNone(fn(960, 995, 1000, 0.6, 1.0, pad=16))

    def test_dialogs_use_accessible_dialog_helper(self):
        src = (WIN / 'gui.pyw').read_text(encoding='utf-8')
        self.assertIn('class AccessibleDialog(tk.Toplevel):', src)
        self.assertNotIn('tk.Toplevel(self)', src)

    def test_accessible_dialog_lifecycle_and_destroyed_opener(self):
        import tkinter as tk
        gui = self._load_gui()
        with tempfile.TemporaryDirectory() as d:
            app = self._make_app(gui, d)
            opener = tk.Button(app, text='Open')
            opener.pack()
            app.update()
            opener.focus_force()
            app.update()
            dlg = gui.AccessibleDialog(app, title='Test Dialog', geometry='300x200')
            entry = tk.Entry(dlg)
            entry.pack()
            dlg.set_initial_focus(entry)
            app.update_idletasks()
            app.update()
            self.assertEqual(str(dlg.transient()), str(app))
            self.assertIs(dlg.focus_get() or dlg.focus_lastfor(), entry)
            # Escape closes and restores focus to opener
            dlg.event_generate('<Escape>')
            app.update_idletasks()
            app.update()
            self.assertFalse(dlg.winfo_exists())
            self.assertIs(app.focus_get() or app.focus_lastfor(), opener)
            # Destroyed opener does not raise on close
            temp_opener = tk.Button(app, text='Temp')
            temp_opener.pack()
            app.update()
            temp_opener.focus_force()
            app.update()
            dlg2 = gui.AccessibleDialog(app, title='Test Dialog 2', geometry='300x200')
            temp_opener.destroy()
            dlg2.close()
            self.assertFalse(dlg2.winfo_exists())

    def test_creation_order_nav_actions_browse_and_doctor(self):
        gui = self._load_gui()
        with tempfile.TemporaryDirectory() as d:
            app = self._make_app(gui, d)
            chain = self._focus_chain(app, limit=300)
            link_texts = [w.cget('text') for w in chain if isinstance(w, gui.Link)]
            # nav visual left-to-right order: Library, Queue, History, Updates, Cache
            nav_expected = ['Library', 'Queue  0', 'History', 'Updates', 'Cache']
            nav_indices = [link_texts.index(t) for t in nav_expected]
            self.assertEqual(nav_indices, sorted(nav_indices), f'nav order wrong: {link_texts}')
            # Card 1 actions visual left-to-right order: New game, Add to queue, Save to library
            act_expected = ['New game', 'Add to queue', 'Save to library']
            act_indices = [link_texts.index(t) for t in act_expected]
            self.assertEqual(act_indices, sorted(act_indices), f'actions order wrong: {link_texts}')

            # _browse: table precedes footer action buttons
            sample_nsp = Path(d) / 'Sample [0100000000000000].nsp'
            sample_nsp.write_bytes(b'nsp')
            app.library.remember(gui.library.selection([sample_nsp], {}))
            win = app._browse('Library')
            app.update_idletasks(); app.update()
            b_chain = self._focus_chain(win, limit=100)
            table_idx = b_chain.index(win.table)
            footer_btns = [w for w in win.footer.winfo_children() if w in b_chain]
            self.assertTrue(footer_btns)
            self.assertTrue(all(table_idx < b_chain.index(b) for b in footer_btns))
            win.close()

            # _open_doctor: top actions and tool paths precede structured check canvas
            doc = app._open_doctor()
            app.update_idletasks(); app.update()
            d_chain = self._focus_chain(doc, limit=100)
            self.assertIn(app._doctor_canvas, d_chain)
            doc.close()

    def test_canvas_autoscroll_and_keyboard_scroll(self):
        gui = self._load_gui()
        with tempfile.TemporaryDirectory() as d:
            app = self._make_app(gui, d)
            app._canvas.yview_moveto(0.0)
            app.update()
            # Ensure canvas overflows at 640x480
            self.assertLess(app._canvas.yview()[1], 1.0)

            # Focusing below-the-fold controls auto-scrolls them into the visible viewport
            for widget in (app.tiles[0], app.btn, app.det_link, app.log):
                widget.focus_force()
                app.update_idletasks()
                app.update()
                bbox = app._canvas.bbox('all')
                content_h = bbox[3] - bbox[1]
                top_f, bot_f = app._canvas.yview()
                v_top, v_bot = top_f * content_h, bot_f * content_h
                w_top = widget.winfo_rooty() - app._inner.winfo_rooty()
                w_bot = w_top + widget.winfo_height()
                self.assertGreaterEqual(w_top, v_top - 2, f'{widget} top clipped above viewport')
                self.assertLessEqual(w_bot, v_bot + 2, f'{widget} bottom clipped below viewport')

            # Keyboard Page Up / Page Down and Up / Down scroll self._canvas
            app._canvas.yview_moveto(0.0)
            app.update()
            app.pill.focus_force()
            app.update()
            app.pill.event_generate('<Next>')
            app.update()
            after_next = app._canvas.yview()[0]
            self.assertGreater(after_next, 0.0)
            app.pill.event_generate('<Prior>')
            app.update()
            self.assertLess(app._canvas.yview()[0], after_next)
            app.pill.event_generate('<Down>')
            app.update()
            after_down = app._canvas.yview()[0]
            self.assertGreater(after_down, 0.0)
            app.pill.event_generate('<Up>')
            app.update()
            self.assertLess(app._canvas.yview()[0], after_down)

            # Arrow keys inside tk.Text (self.log) do not scroll outer canvas
            app.log.focus_force()
            app.update()
            pos_before = app._canvas.yview()[0]
            app.log.event_generate('<Up>')
            app.log.event_generate('<Down>')
            app.update()
            self.assertAlmostEqual(app._canvas.yview()[0], pos_before, places=4)

    def test_browse_in_place_tabs_and_dialog_scrollbars(self):
        import tkinter as tk
        from tkinter import ttk
        gui = self._load_gui()
        with tempfile.TemporaryDirectory() as d:
            app = self._make_app(gui, d)
            app.queue_link.focus_force()
            app.update()
            win = app._browse('Library')
            app.update_idletasks(); app.update()
            self.assertIsInstance(win, gui.AccessibleDialog)
            self.assertIs(win.focus_get(), win.table)

            # Switching tabs via tab link reuses the same Toplevel and keeps focus on the tab link
            win.set_tab('Queue', focus_target='tab')
            app.update_idletasks(); app.update()
            self.assertIs(app.browser, win)
            self.assertEqual(win.current_tab, 'Queue')
            self.assertIs(win.focus_get(), win.tabs['Queue'][0])

            # Switching via _browse('History') reuses the same Toplevel and focuses table
            win2 = app._browse('History')
            app.update_idletasks(); app.update()
            self.assertIs(win2, win)
            self.assertEqual(win.current_tab, 'History')
            self.assertEqual(tuple(win.table['columns'])[-1], 'Built')
            self.assertIs(win.focus_get(), win.table)

            win.event_generate('<Escape>')
            app.update_idletasks(); app.update()
            self.assertFalse(win.winfo_exists())
            self.assertIs(app.focus_get() or app.focus_lastfor(), app.queue_link)

            # _cache has vertical scrollbar and Escape dismissal
            with mock.patch.object(gui.library, 'cache_groups', return_value=[]):
                cwin = app._cache()
                app.update_idletasks(); app.update()
                self.assertIsInstance(cwin, gui.AccessibleDialog)
                def _walk(w):
                    for child in w.winfo_children():
                        yield child
                        yield from _walk(child)
                sbs = [w for w in _walk(cwin) if isinstance(w, ttk.Scrollbar)]
                lbs = [w for w in _walk(cwin) if isinstance(w, tk.Listbox)]
                self.assertEqual(len(sbs), 1)
                self.assertEqual(len(lbs), 1)
                self.assertIs(cwin.focus_get() or cwin.focus_lastfor(), lbs[0])
                lbs[0].focus_force(); app.update()
                cwin.event_generate('<Escape>')
                app.update_idletasks(); app.update()
                self.assertFalse(cwin.winfo_exists())

            # _catalog has vertical scrollbar, focus_style(BORDER), and Escape dismissal
            catalogs = sorted((REPO / 'dm/games').glob('*/achievements.tsv'))
            self.assertTrue(catalogs)
            tid = catalogs[0].parent.name
            fake_nsp = Path(d) / f'TestGame [{tid}].nsp'
            fake_nsp.write_bytes(b'')
            app.files = [str(fake_nsp)]
            cat_win = app._catalog()
            app.update_idletasks(); app.update()
            self.assertIsInstance(cat_win, gui.AccessibleDialog)
            c_sbs = [w for f in cat_win.winfo_children() for w in f.winfo_children() if isinstance(w, ttk.Scrollbar)]
            c_txts = [w for f in cat_win.winfo_children() for w in f.winfo_children() if isinstance(w, tk.Text)]
            self.assertEqual(len(c_sbs), 1)
            self.assertEqual(len(c_txts), 1)
            self.assertEqual(int(c_txts[0].cget('highlightthickness')), gui.FOCUS_THICKNESS)
            self.assertEqual(c_txts[0].cget('highlightcolor'), gui.FOCUS_COLOR)
            self.assertIs(cat_win.focus_get() or cat_win.focus_lastfor(), c_txts[0])
            c_txts[0].focus_force(); app.update()
            cat_win.event_generate('<Escape>')
            app.update_idletasks(); app.update()
            self.assertFalse(cat_win.winfo_exists())


class SdkAutoCuts(unittest.TestCase):
    def _synth_sdk(self, sym_name=b'_ZN2nn2os6detail20AddressRegionManagerC2Ev', include_align=True):
        img = bytearray(0x2000)
        # MOD0 header at 0x80, pointer at offset 4
        struct.pack_into('<I', img, 4, 0x80)
        struct.pack_into('<4si', img, 0x80, b'MOD0', 0x100 - 0x80)
        # Dynamic table at 0x100: DT_SYMTAB (6) -> 0x200, DT_STRTAB (5) -> 0x230, DT_NULL (0)
        struct.pack_into('<qQqQqQ', img, 0x100, 6, 0x200, 5, 0x230, 0, 0)
        # Strtab at 0x230: \0 + sym_name + \0
        img[0x231:0x231 + len(sym_name)] = sym_name
        # Symtab at 0x200: null sym (24 bytes), then sym #1 at 0x218 pointing to 0x400 (size 0x40)
        struct.pack_into('<IBBHQQ', img, 0x218, 1, 0, 0, 1, 0x400, 0x40)
        # Constructor at 0x400: two #0x3fe00000 loads (mov w8, #0x3fe00000; orr w9, wzr, #0x3fe00000)
        img[0x404:0x408] = bytes.fromhex('08fca752')
        img[0x410:0x414] = bytes.fromhex('e9230b32')
        if include_align:
            # AllocateAddressRegion snippet at 0x450:
            # mov w8, #0x2000000  (0x52a04008)
            # lsr x9, x0, #30     (0xd35efc09)
            # mov w10, #0x40000000 (0x52a8000a)
            struct.pack_into('<III', img, 0x450, 0x52a04008, 0xd35efc09, 0x52a8000a)
        return bytes(img)

    def test_finds_node_area_and_alignment_cuts(self):
        import sdk_auto_cuts
        cuts = sdk_auto_cuts.find(self._synth_sdk(), 0x1000, log=lambda _: None)
        self.assertEqual(len(cuts), 3)
        self.assertEqual((cuts[0][0], cuts[0][1], cuts[0][2]), (0x404, '08fca752', '087ca052'))
        self.assertEqual((cuts[1][0], cuts[1][1], cuts[1][2]), (0x410, 'e9230b32', '097ca052'))
        self.assertEqual((cuts[2][0], cuts[2][1], cuts[2][2]), (0x458, '0a00a852', '0a40a052'))

    def test_skips_when_symbol_missing(self):
        import sdk_auto_cuts
        cuts = sdk_auto_cuts.find(self._synth_sdk(sym_name=b'_ZN2nn2os5OtherEv'), 0x1000, log=lambda _: None)
        self.assertEqual(cuts, [])


class EmuHelpers(unittest.TestCase):
    def test_oodle_and_glslc_helpers(self):
        try:
            import oodle_emu, glslc_emu
        except ImportError as e:
            self.skipTest(f'unicorn not installed: {e}')
        self.assertEqual(oodle_emu.func_start([0x100, 0x200, 0x350], 0x240), 0x200)
        self.assertEqual(oodle_emu.func_next([0x100, 0x200, 0x350], 0x200, 0x500), 0x350)
        self.assertEqual(oodle_emu.func_next([0x100, 0x200, 0x350], 0x350, 0x500), 0x500)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            exefs = root / 'extract/v0/ExeFS'; exefs.mkdir(parents=True)
            (exefs / 'main').write_bytes(b'NSO0')
            patched = root / 'patched_v0'; patched.mkdir()
            self.assertEqual(oodle_emu.exefs_for(patched), exefs.resolve())
            self.assertIsNone(glslc_emu.glslc_module(exefs))
        self.assertEqual(glslc_emu.fnv(b''), 0xcbf29ce484222325)
        self.assertEqual(glslc_emu.fnv(b'foobar'), 0x85944171f73967e8)


class WinSpawnShaderPool(unittest.TestCase):
    def test_prewarm_only_for_large_or_full_ios_compiles(self):
        import dmsh_win_pool as pool
        ios, pch = mock.Mock(DEPTH=['-depth']), mock.Mock()
        ios.tools.return_value = (['metal', '-c'], ['metallib'])
        with mock.patch.dict(sys.modules, ios_metal=ios, dmsh_pch=pch), \
                mock.patch.object(sys, 'path', sys.path.copy()), \
                mock.patch.dict(os.environ, {'IOSOUT': 'out'}, clear=True), \
                mock.patch.object(pool.cf, 'ThreadPoolExecutor') as executor:
            for args, env in [(['key'], {}), ([], {'DMSH_PCH': '0'}),
                              ([], {'DMSH_SOURCE_ONLY': '1'}), ([], {'IOSOUT': ''}),
                              ([], {'DMSH_PROCS': '0'})]:
                with mock.patch.object(sys, 'argv', ['build', 'pkg', 'cache', *args]), \
                        mock.patch.dict(os.environ, env):
                    pool.prewarm_ios()
            executor.assert_not_called()
            with mock.patch.object(sys, 'argv', ['build', 'pkg', 'cache']):
                pool.prewarm_ios()
            executor.return_value.submit.assert_called_once_with(pch.header, ['metal', '-c', '-depth'])
            executor.return_value.shutdown.assert_called_once_with(wait=False)

    def test_worker_definitions_have_all_their_build_inputs(self):
        # Check the real driver's dependency tree without running its top
        # level (which validates the tools and removes old shader outputs).
        import builtins, dis, marshal, types
        import dmsh_win_pool as pool
        code = marshal.loads(pool._worker_code(str(REPO / 'dm/gfx/tools/dmsh_build.py')))
        defs = {c.co_name: c for c in code.co_consts if isinstance(c, types.CodeType)}
        defined = {i.argval for i in dis.get_instructions(code) if i.opname == 'STORE_NAME'}
        self.assertFalse(defined.intersection(pool._WORKER_GLOBALS))

        def dependencies(c):
            names = {i.argval for i in dis.get_instructions(c) if i.opname == 'LOAD_GLOBAL'}
            for child in c.co_consts:
                if isinstance(child, types.CodeType):
                    names.update(dependencies(child))
            return names

        seen, pending = set(), {'fin_worker', 'mac_compile', 'SourceOutputs'}
        while pending:
            name = pending.pop()
            seen.add(name)
            if name in defs:
                pending.update(dependencies(defs[name]) - seen)
        local = {'STORE', 'MTL', 'ios_metal', 'OLD_IMAGE', 'PRE_STATS', 'VIN_STATS', 'PULL_STATS', 'BC_STATS',
                 'SIDE_STATS', 'BF_STATS', 'COUNTERS', 'DONE', 'PROGRESS', '_prog', '_prog_step',
                 'keys', 'NMISS', 'packs', 'packs_lock', 'jobs', 'c1s', 'xerr'}
        self.assertEqual(seen - defined - local - set(pool._WORKER_GLOBALS) - set(dir(builtins)), set())

    def test_batch_keeps_metal_parallel_and_restores_mesh_concurrency(self):
        import dmsh_win_pool as pool
        state = {'NJ': 12, 'BATCH': 48}
        workers = pool._WinSpawnPool(8, state)
        self.assertEqual((state['BATCH'], state['NJ'], workers._max_workers), (48, 3, 8))
        workers.shutdown()
        self.assertEqual(state['NJ'], 12)

    @unittest.skipUnless(os.name == 'nt', 'Windows Vulkan SDK')
    def test_cross_dll_matches_cli_and_declines_unknown_options(self):
        import dmsh_win_pool as pool
        exe = toolchain.tool_on_path('spirv-cross')
        glsl = toolchain.tool_on_path('glslangValidator') or toolchain.tool_on_path('glslang')
        if not exe or not glsl: self.skipTest('Vulkan SDK not installed')
        flags = ['--msl', '--msl-version', '30200', '--msl-argument-buffers',
                 '--msl-texture-buffer-native', '--msl-pad-fragment-output']
        self.assertIsNone(pool._cross_library(exe, flags + ['--flip-vert-y']))
        library = pool._cross_library(exe, flags)
        if not library: self.skipTest('Matching SPIRV-Cross DLL unavailable')
        def cli(spv, output):
            return subprocess.run([exe, *flags, spv, '--output', output], capture_output=True, text=True)
        original = mock.Mock(side_effect=cli)
        self.assertIs(pool._cross_msl((library[0], b'other revision'), original), original)
        cross = pool._cross_msl(library, original)
        with tempfile.TemporaryDirectory() as d:
            src, spv, out, ref = [Path(d) / n for n in ('shader.frag', 'a.spv', 'out.metal', 'ref.metal')]
            for value in (1, 2):
                src.write_text(f'#version 450\nlayout(location=0) out vec4 c; void main(){{c=vec4({value}.0);}}')
                subprocess.run([glsl, '-V', src, '-o', spv], check=True, capture_output=True)
                self.assertEqual(cli(spv, ref).returncode, 0)
                self.assertEqual(cross(spv, out).returncode, 0)
                self.assertEqual(out.read_text(), ref.read_text())
            original.assert_called_once()  # first output proved the DLL and CLI agree
            spv.write_bytes(b'bad')
            self.assertNotEqual(cross(spv, out).returncode, 0)
            self.assertEqual(original.call_count, 2)

    @unittest.skipUnless(os.name == 'nt', 'Windows-only spawn shader pool')
    def test_served_remote_tcp_roundtrip(self):
        if 'fcntl' not in sys.modules:
            import importlib.util as _iu
            _sp = _iu.spec_from_file_location('_nxw_shim_test', WIN / 'pyshim/sitecustomize.py')
            assert _sp is not None and _sp.loader is not None
            _sp.loader.exec_module(_iu.module_from_spec(_sp))
        sys.path.insert(0, str(REPO / 'dm/tools'))
        import shader_cache
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / 'cas.db'
            store = shader_cache.Store(db)
            served = shader_cache.Served(store, 2)
            try:
                r1 = shader_cache.Remote.connect(served.connect_info())
                r2 = shader_cache.BufferedRemote.connect(served.connect_info())
                try:
                    r1.put('metallib/ios/a.metallib', b'MTLB' + b'x' * 200)
                    self.assertTrue(r2.has('metallib/ios/a.metallib'))
                    self.assertEqual(r2.get('metallib/ios/a.metallib'), b'MTLB' + b'x' * 200)
                    with mock.patch.object(store, 'put_many_prepared', wraps=store.put_many_prepared) as writes:
                        with r2.batch():
                            r2.put('stage/k/1', b'one' * 40)
                            with r2.batch(): r2.put('stage/k/2', b'two' * 40)
                            self.assertFalse(store.db.in_transaction)
                        writes.assert_called_once()
                    # Second write of an already-stored blob links by digest (payload=None) without resending bytes.
                    with mock.patch.object(store, 'put_many_prepared', wraps=store.put_many_prepared) as writes2:
                        with r2.batch():
                            r2.put('stage/k/1_dup', b'one' * 40)
                        writes2.assert_called_once()
                        sent_items = writes2.call_args.args[0]
                        self.assertEqual(len(sent_items), 1)
                        self.assertIsNone(sent_items[0][3])
                    self.assertEqual(r1.get('stage/k/1_dup'), b'one' * 40)
                    # Cross-worker in-flight deduplication: a second worker waits for the owner until release.
                    import threading, time
                    self.assertTrue(r1.inflight_acquire('metallib/ios/shared.metallib'))
                    got = []
                    def waiter():
                        got.append(r2.inflight_acquire('metallib/ios/shared.metallib'))
                    t = threading.Thread(target=waiter); t.start()
                    time.sleep(0.05)
                    self.assertEqual(got, [])
                    r1.inflight_release('metallib/ios/shared.metallib')
                    t.join(timeout=5)
                    self.assertEqual(got, [False])
                    for read in (False, True):
                        with self.assertRaises(RuntimeError), r2.batch():
                            r2.put('stage/k/1', b'changed')
                            if read: self.assertEqual(r2.get('stage/k/1'), b'changed')
                            raise RuntimeError('interrupted')
                        self.assertEqual(r1.get('stage/k/1'), b'one' * 40)
                    self.assertEqual(r1.get('stage/k/1'), b'one' * 40)
                    self.assertEqual(r1.get('stage/k/2'), b'two' * 40)
                    names = ['stage/k/1', 'stage/k/2']
                    outputs = [db.parent / 'one', db.parent / 'two']
                    with mock.patch.object(r1, '_call', wraps=r1._call) as call:
                        self.assertTrue(r1.restore_group(names, outputs))
                        call.assert_called_once_with('get_raw_group', names)
                    self.assertEqual([p.read_bytes() for p in outputs], [b'one' * 40, b'two' * 40])
                    outputs[0].unlink()
                    self.assertFalse(r1.restore_group([names[0], 'missing'], outputs))
                    self.assertFalse(outputs[0].exists())
                    r1.delete_prefix('stage/k/')
                    self.assertFalse(r2.has('stage/k/1'))
                finally:
                    r1.close(); r2.close()
            finally:
                served.close(); store.close()

    def test_dmsh_build_ast_anchors(self):
        import ast
        build_py = REPO / 'dm/gfx/tools/dmsh_build.py'
        tree = ast.parse(build_py.read_text(encoding='utf-8'), filename=str(build_py))
        cut_idx = end_idx = None
        for idx, node in enumerate(tree.body):
            if (cut_idx is None and isinstance(node, ast.Assign)
                    and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id == 'keys'
                    and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Name)
                    and node.value.func.id == 'build_keys'):
                cut_idx = idx
            elif (cut_idx is not None and isinstance(node, ast.Assign)
                    and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id == 'SERVED'):
                end_idx = idx
                break
        self.assertIsNotNone(cut_idx, 'keys = build_keys(...) anchor missing in dmsh_build.py')
        self.assertIsNotNone(end_idx, 'SERVED anchor missing in dmsh_build.py')
        fn_names = {n.name for n in tree.body[cut_idx:end_idx] if isinstance(n, ast.FunctionDef)}
        self.assertIn('fin_worker', fn_names)


class Achievements(unittest.TestCase):
    def test_bundled_catalogs_valid(self):
        import fetch_achievements as fa
        catalogs = sorted((REPO / 'dm/games').glob('*/achievements.tsv'))
        self.assertGreaterEqual(len(catalogs), 2)
        for tsv in catalogs:
            entries, errs = fa.validate_catalog(tsv, check_icons=True)
            self.assertEqual(errs, [], f'{tsv} validation errors: {errs}')
            self.assertGreater(len(entries), 0)

    def test_format_and_trigger_validation(self):
        import fetch_achievements as fa
        rows = [
            {'id': '01_intro', 'title': 'First Step', 'description': 'Finish intro', 'global_pct': 91.2, 'hidden': False, 'trigger': 'hook'},
            {'id': '02_boss', 'title': 'Boss Down', 'description': 'Defeat boss', 'global_pct': 34.5, 'hidden': True, 'trigger': 'hook:deadbeef'},
            {'id': '03_hp', 'title': 'Full HP', 'description': 'Reach 100 HP', 'global_pct': 12.0, 'hidden': False, 'trigger': 'mem:delta:u32:main+0x1200->+0x18>=100 && u8:heap+0x40==1'},
            {'id': '04_save', 'title': 'Clear', 'description': 'Beat game', 'global_pct': 5.5, 'hidden': True, 'trigger': 'save:exists:slot0.sav && contains:slot0.sav:CLEAR && u32:slot0.sav@0x10>=1'},
        ]
        tsv_text = fa.format_tsv(rows, header_comments=['Test Game (0100000000000000)'])
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'achievements.tsv'
            p.write_text(tsv_text, encoding='utf-8')
            parsed, errs = fa.validate_catalog(p, check_icons=False)
            self.assertEqual(errs, [])
            self.assertEqual(len(parsed), 4)
        self.assertIsNotNone(fa.validate_trigger('bad:expr'))
        self.assertIsNotNone(fa.validate_trigger('mem:badtype:main+0x10==1'))
        self.assertIsNotNone(fa.validate_trigger('save:u32:slot0.sav==1'))

    def test_traversal_save_paths_and_unsafe_ids_rejected(self):
        import fetch_achievements as fa
        # Valid nested relative save path is allowed
        self.assertIsNone(fa.validate_trigger('save:exists:slot0/save.dat && contains:slot0/save.dat:OK && u8:slot0/save.dat@0==0x4f'))

        # Traversal, absolute, backslash, and dot segments must be rejected
        for bad_trig in (
            'save:exists:../canary_outside_save.txt',
            'save:contains:../canary_outside_save.txt:NX_CANARY_MARKER_42',
            'save:u8:../canary_outside_save.txt@0==0x4e',
            'save:exists:/etc/passwd',
            'save:exists:\\windows\\win.ini',
            'save:exists:sub\\..\\secret.sav',
            'save:exists:./valid.sav',
            'save:exists:slot0//save.dat',
            'save:exists:slot0/../../escape.sav',
        ):
            self.assertIsNotNone(fa.validate_trigger(bad_trig), f'expected error for {bad_trig!r}')

        # Catalog with 1 valid trigger and 3 traversal triggers reports errors for all 3 traversal rows
        tsv = '\n'.join([
            'id\ttitle\tdescription\tglobal_pct\thidden\ttrigger',
            'baseline_valid\tValid Save\tChecks file inside save dir\t50.0\t0\tsave:exists:valid.sav',
            'trav_exists\tExists Probe\tProbes file outside save dir\t10.0\t0\tsave:exists:../canary_outside_save.txt',
            'trav_contains\tContains Probe\tSearches file outside save dir\t10.0\t0\tsave:contains:../canary_outside_save.txt:NX_CANARY_MARKER_42',
            'trav_offset\tOffset Probe\tReads byte outside save dir\t10.0\t0\tsave:u8:../canary_outside_save.txt@0==0x4e',
        ]) + '\n'
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'achievements.tsv'
            p.write_text(tsv, encoding='utf-8')
            _, errs = fa.validate_catalog(p, check_icons=False)
            self.assertEqual(len(errs), 3, f'expected 3 traversal errors, got: {errs}')

            # Unsafe achievement IDs must be rejected by validate_catalog
            bad_ids_tsv = '\n'.join([
                'id\ttitle\tdescription\tglobal_pct\thidden\ttrigger',
                '../escape\tBad 1\tdesc\t0.0\t0\thook',
                'dir/name\tBad 2\tdesc\t0.0\t0\thook',
                'dir\\name\tBad 3\tdesc\t0.0\t0\thook',
                '..\tBad 4\tdesc\t0.0\t0\thook',
                'a..b\tBad 5\tdesc\t0.0\t0\thook',
            ]) + '\n'
            p_ids = Path(d) / 'bad_ids.tsv'
            p_ids.write_text(bad_ids_tsv, encoding='utf-8')
            _, id_errs = fa.validate_catalog(p_ids, check_icons=False)
            self.assertEqual(len(id_errs), 5, f'expected 5 unsafe-ID errors, got: {id_errs}')

        self.assertEqual(fa.sanitize_icon_stem('..'), 'achievement')
        self.assertEqual(fa.sanitize_icon_stem('../foo'), 'achievement')

    def test_obs_achievement_constant_and_wiring_parity(self):
        import re
        dm_h = (REPO / 'dm/host/dm.h').read_text(encoding='utf-8')
        patch_py = (REPO / 'dm/tools/patch_nso.py').read_text(encoding='utf-8')
        m_c = re.search(r'OBS_ACHIEVEMENT\s*=\s*(\d+)', dm_h)
        self.assertIsNotNone(m_c, 'OBS_ACHIEVEMENT missing in dm/host/dm.h')
        assert m_c is not None
        self.assertIn('OBS_ACHIEVEMENT', patch_py)
        self.assertIn(f', {m_c.group(1)}', patch_py)

        # Host source list picks up hle_achievements.c automatically
        items, _ = build_app.host_sources(Path('/tmp/gh'), Path('/tmp/msl'))
        names = {f.name for f, _, _ in items}
        self.assertIn('hle_achievements.c', names)

        # UI and packaging parity across Swift, UIKit Launcher.m, build_ipa.sh, and build_app.py
        ui_m = (REPO / 'dm/ios/Sources/DmAchievementsUI.m').read_text(encoding='utf-8')
        self.assertIn('void dm_achievements_show(void)', ui_m)
        self.assertIn('void front_achievement_unlocked(', ui_m)
        for rel in ('dm/ios/Sources/GameMenu.swift', 'win/ios/Launcher.m'):
            self.assertIn('dm_achievements_show', (REPO / rel).read_text(encoding='utf-8'), rel)
        for rel in ('dm/ios/tools/build_ipa.sh', 'win/build_app.py'):
            src = (REPO / rel).read_text(encoding='utf-8')
            self.assertIn('achievements.tsv', src, rel)
            self.assertIn('achievements_icons', src, rel)

    def test_achievements_ui_accessibility(self):
        import re
        ui_m = (REPO / 'dm/ios/Sources/DmAchievementsUI.m').read_text(encoding='utf-8')
        mac_m = (REPO / 'dm/host/front_mac.m').read_text(encoding='utf-8')

        # Req 1: Modal focus containment, focus notifications, and escape gesture
        self.assertIn('_detailScrim.accessibilityViewIsModal = YES;', ui_m)
        self.assertIn('UIAccessibilityPostNotification(UIAccessibilityScreenChangedNotification, self.detTitleLabel);', ui_m)
        self.assertIn('UIAccessibilityPostNotification(UIAccessibilityScreenChangedNotification, focusTarget);', ui_m)
        self.assertIn('- (BOOL)accessibilityPerformEscape', ui_m)

        # Req 2: Grouped card button semantics, headers, and grouped progress summary
        self.assertIn('cell.isAccessibilityElement = YES;', ui_m)
        self.assertIn('cell.accessibilityTraits = UIAccessibilityTraitButton;', ui_m)
        self.assertIn('cell.accessibilityLabel = ', ui_m)
        self.assertIn('cell.accessibilityHint = ', ui_m)
        self.assertIn('hdrLbl.accessibilityTraits |= UIAccessibilityTraitHeader;', ui_m)
        self.assertIn('_detTitleLabel.accessibilityTraits |= UIAccessibilityTraitHeader;', ui_m)
        self.assertIn('progCard.isAccessibilityElement = YES;', ui_m)
        self.assertIn('_progCard.accessibilityLabel = ', ui_m)

        # Req 3: Status announcements on iOS and macOS without blocking gameplay input
        self.assertIn('static void ach_post_a11y_announcement(NSString *message)', ui_m)
        self.assertIn('UIAccessibilityPostNotification(UIAccessibilityAnnouncementNotification, message);', ui_m)
        self.assertGreaterEqual(len(re.findall(r'\bach_post_a11y_announcement\s*\(', ui_m)), 6)  # def + toast + filter + global + item + reset
        self.assertIn('shadowWrap.userInteractionEnabled = NO;', ui_m)
        self.assertIn('NSAccessibilityPostNotificationWithUserInfo(', mac_m)
        self.assertIn('NSAccessibilityAnnouncementRequestedNotification', mac_m)
        self.assertIn('NSAccessibilityAnnouncementKey', mac_m)
        self.assertIn('NSAccessibilityPriorityMedium', mac_m)

        # Req 4: Finite shimmer (<5s) and Reduce Motion gating on iOS and macOS
        self.assertNotIn('HUGE_VALF', ui_m)
        self.assertIn('UIAccessibilityReduceMotionStatusDidChangeNotification', ui_m)
        self.assertIn('removeAnimationForKey:@"shimmer"', ui_m)
        self.assertGreaterEqual(ui_m.count('UIAccessibilityIsReduceMotionEnabled()'), 7)
        self.assertIn('NSWorkspace.sharedWorkspace.accessibilityDisplayShouldReduceMotion', mac_m)

        # Req 5: Dynamic Type (UIFontMetrics) and self-sizing / scrollable containers
        fixed_fonts = re.findall(r'\[UIFont\s+(?:systemFontOfSize|monospacedDigitSystemFontOfSize):[^\]]+\]', ui_m)
        self.assertEqual(len(fixed_fonts), 2, f'Unexpected unscaled UIFont calls: {fixed_fonts}')
        self.assertIn('UIFontMetrics metricsForTextStyle:', ui_m)
        self.assertGreaterEqual(ui_m.count('adjustsFontForContentSizeCategory = YES;'), 18)
        self.assertIn('UIScrollView *sidebarScroll = [UIScrollView new];', ui_m)
        self.assertIn('UIScrollView *detScroll = [UIScrollView new];', ui_m)
        self.assertIn('[progCard.heightAnchor constraintGreaterThanOrEqualToConstant:60.0]', ui_m)
        self.assertIn('[_tierBadge.heightAnchor constraintGreaterThanOrEqualToConstant:17.0]', ui_m)
        self.assertIn('[_detTierPill.heightAnchor constraintGreaterThanOrEqualToConstant:20.0]', ui_m)
        self.assertIn('[_detStatusPill.heightAnchor constraintGreaterThanOrEqualToConstant:20.0]', ui_m)
        self.assertIn('[pctLbl.heightAnchor constraintGreaterThanOrEqualToConstant:22.0]', ui_m)
        self.assertIn('boundingRectWithSize:', ui_m)

        # Req 6: Minimum 44x44pt target sizes on all five interactive buttons
        for btn in ('resetBtn', '_globalHiddenBtn', '_detRevealBtn', 'detCloseBtn'):
            self.assertIn(f'[{btn}.widthAnchor constraintGreaterThanOrEqualToConstant:44.0]', ui_m)
            self.assertIn(f'[{btn}.heightAnchor constraintGreaterThanOrEqualToConstant:44.0]', ui_m)
        self.assertIn('[closeBtn.widthAnchor constraintEqualToConstant:44.0]', ui_m)
        self.assertIn('[closeBtn.heightAnchor constraintEqualToConstant:44.0]', ui_m)

        # Req 7: Contrast >= 4.5:1 for tapHint and locked cell.descLabel
        self.assertNotIn('tapHint.textColor = [UIColor colorWithWhite:0.45', ui_m)
        self.assertIn('tapHint.textColor = [UIColor colorWithWhite:0.66 alpha:1.0];', ui_m)
        self.assertNotIn('[UIColor colorWithWhite:0.46 alpha:1.0]', ui_m)
        self.assertIn('[UIColor colorWithWhite:0.66 alpha:1.0]', ui_m)

    def test_achievements_env_allowlist_parity(self):
        import re
        # Env switch registration and player_env.h allowlist parity (survives upstream merges)
        env_rows = {}
        for line in (REPO / 'docs/env_switches.tsv').read_text(encoding='utf-8').splitlines()[1:]:
            cols = line.split('\t')
            if len(cols) == 3:
                env_rows[cols[0]] = cols[1]
        self.assertEqual(env_rows.get('DM_ACHIEVEMENTS'), 'switch')
        self.assertEqual(env_rows.get('DM_ACHIEVEMENTS_DIR'), 'path')

        player_env_h = (REPO / 'dm/ios/Sources/player_env.h').read_text(encoding='utf-8')
        m_allowed = re.search(r'allowed\[\]\s*=\s*\{([^}]*)\}', player_env_h, re.S)
        self.assertIsNotNone(m_allowed, 'allowed[] table missing in dm/ios/Sources/player_env.h')
        assert m_allowed is not None
        allowed_keys = re.findall(r'"(DM_[A-Z0-9_]+)"', m_allowed.group(1))
        self.assertEqual(allowed_keys, sorted(allowed_keys), 'player_env.h allowed[] must remain ASCII-sorted')
        self.assertIn('DM_ACHIEVEMENTS', allowed_keys)
        self.assertIn('DM_ACHIEVEMENTS_DIR', allowed_keys)

        main_m = (REPO / 'dm/ios/Sources/main.m').read_text(encoding='utf-8')
        self.assertRegex(main_m, r'setenv\("DM_ACHIEVEMENTS_DIR",[^;]+,\s*0\)')


class RomfsOverlayAndIcons(unittest.TestCase):
    def test_exefs_patch_split_dirs_windows_drives(self):
        import exefs_patch
        with mock.patch.object(exefs_patch.os, 'name', 'nt'):
            self.assertEqual(exefs_patch.split_dirs(r'C:\mods\a'), [r'C:\mods\a'])
            self.assertEqual(exefs_patch.split_dirs(r'C:\mods\a:D:\mods\b'), [r'C:\mods\a', r'D:\mods\b'])
            self.assertEqual(exefs_patch.split_dirs(r'C:/mods/a;D:/mods/b'), ['C:/mods/a', 'D:/mods/b'])
            self.assertEqual(exefs_patch.split_dirs(''), [])

    def test_mod_overlay_maps(self):
        with tempfile.TemporaryDirectory() as d:
            m1, m2 = Path(d) / 'mod1', Path(d) / 'mod2'
            m1.mkdir(); m2.mkdir()
            spec = f'{m1}:{m2}'
            got = build_app.mod_overlay_maps(spec)
            self.assertEqual(got, [('000', str(m1.resolve())), ('001', str(m2.resolve()))])
            self.assertEqual(build_app.mod_overlay_maps(''), [])
            with self.assertRaises(SystemExit):
                build_app.mod_overlay_maps(str(Path(d) / 'does_not_exist'))

    def test_make_icons_center_crops_non_square(self):
        try:
            from PIL import Image  # pyright: ignore[reportMissingImports]  # optional Pillow package
        except ImportError:
            self.skipTest('Pillow not installed')
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            src = root / 'wide.png'
            app = root / 'app'; app.mkdir()
            # 200x100 image: red left/right bars (0..50, 150..200), pure green 100x100 center square
            im = Image.new('RGB', (200, 100), (255, 0, 0))
            im.paste(Image.new('RGB', (100, 100), (0, 255, 0)), (50, 0))
            im.save(src, 'PNG')
            self.assertTrue(build_app.make_icons(src, app))
            out = Image.open(app / 'AppIcon.png')
            self.assertEqual(out.size, (1024, 1024))
            # Center crop removes red side bars completely: corners and center are green
            for xy in ((4, 4), (512, 512), (1019, 1019)):
                r, g, b = out.getpixel(xy)
                self.assertLess(r, 10)
                self.assertGreater(g, 245)
                self.assertLess(b, 10)


class SyncHelperPrefixes(unittest.TestCase):
    def test_prefix_entries_exist_in_repo(self):
        for name, prefixes in (
            ('MIRROR_PREFIXES', sync_helper.MIRROR_PREFIXES),
            ('COMPILE_CHECK_PREFIXES', sync_helper.COMPILE_CHECK_PREFIXES),
        ):
            for entry in prefixes:
                target = REPO / entry
                if entry.endswith('/'):
                    self.assertTrue(target.is_dir(), f'{name} directory prefix does not exist: {entry}')
                else:
                    self.assertTrue(target.is_file(), f'{name} file entry does not exist: {entry}')

    def test_matches_dmsh_chain_header(self):
        self.assertTrue(sync_helper._matches('dm/gfx/nvn/dmsh_chain.h', sync_helper.MIRROR_PREFIXES))
        self.assertFalse(sync_helper._matches('dm/gfx/tools/dmsh_chain.h', sync_helper.MIRROR_PREFIXES))
        self.assertFalse(sync_helper._matches('dm/gfx/nvn/dmsh_chain.h.bak', sync_helper.MIRROR_PREFIXES))


if __name__ == '__main__':
    unittest.main(verbosity=2)
