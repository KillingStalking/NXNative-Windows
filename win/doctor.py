#!/usr/bin/env python3
# Checks the Windows toolchain the nxnative Windows port needs and says how to get what is missing. Exit code 0 = everything a build needs is there.
# Usage: win/doctor.py [--json]
import concurrent.futures as cf, importlib, importlib.util, json, re, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import toolchain as tc


def run(cmd):
    try: r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e: return 1, str(e)
    return r.returncode, ((r.stdout or '') + (r.stderr or '')).strip()


def checks():
    out = []
    def add(name, ok, detail, how='', required=True, manual=False, label=None, gui_how=None, action_kind='', url=''):
        item = {
            'name': name,
            'label': name if label is None else label,
            'ok': bool(ok),
            'detail': detail,
            'how': how,
            'gui_how': how if gui_how is None else gui_how,
            'required': required,
            'manual': bool(manual),
        }
        if action_kind: item['action_kind'] = action_kind
        if url: item['url'] = url
        out.append(item)

    if tc.WINDOWS:
        add('Windows', True, sys.platform, label='Windows', gui_how='')
    else:
        add('Linux with Wine (runs the Windows Metal compiler)', tc.wine(), tc.wine() or 'wine not found',
            'install wine (apt install wine64), or set "wine" in win/toolchain.json',
            label='Linux with Wine (runs the Windows Metal compiler)',
            gui_how='Install Wine for your Linux distribution, or configure a custom Wine path in win/toolchain.json.')
    add('Python 3.12+', sys.version_info >= (3, 12), sys.version.split()[0],
        'https://www.python.org/downloads/',
        label='Python 3.12 or later',
        gui_how='Install Python 3.12 or later from python.org/downloads.',
        action_kind='url', url='https://www.python.org/downloads/')
    for m, pip, req, note, lbl in (
        ('lz4.block', 'lz4', True, '', 'Python package: lz4'),
        ('capstone', 'capstone', True, '', 'Python package: capstone'),
        ('fontTools', 'fonttools', True, '', 'Python package: fontTools'),
        ('zbic', 'zbic', True, '', 'Python package: zbic'),
        ('PIL', 'pillow', False, 'app icon resizing', 'Python package: Pillow (app icon resizing)'),
        ('unicorn', 'unicorn', False, 'ARM64 Oodle/LZ5/GLSLC emulation (Unreal, Trinity, Bayonetta 3, etc.)',
         'Python package: Unicorn (optional ARM64 emulation)'),
    ):
        ok = _spec_ok(m)
        how = f'python -m pip install {pip}' + (f' ({note})' if note else '')
        gui_how = (f'Optional ({note}). Click "Install missing" to install it automatically.'
                   if note else 'Click "Install missing" to install this Python package automatically.')
        add(f'python module {m}', ok, '', how, required=req, label=lbl, gui_how=gui_how, action_kind='setup')
    zs = any(_spec_ok(m) for m in ('compression.zstd', 'backports.zstd'))
    add('python zstd (compression.zstd / backports.zstd)', zs, '',
        'python -m pip install backports.zstd (Python before 3.14)',
        label='Python Zstandard support',
        gui_how='Click "Install missing" to install Zstandard support for Python.',
        action_kind='setup')

    dn = tc.dotnet()
    clang = tc.llvm_tool('clang')
    m_ios, ml_ios = tc.metal_tool('iphoneos', 'metal'), tc.metal_tool('iphoneos', 'metallib')
    m_mac, ml_mac = tc.metal_tool('macosx', 'metal'), tc.metal_tool('macosx', 'metallib')

    # Run independent external version probes concurrently
    futs = {}
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        if dn: futs['dotnet'] = ex.submit(run, [dn, '--list-sdks'])
        if clang: futs['clang'] = ex.submit(run, [clang, '--version'])
        if m_ios: futs['iphoneos'] = ex.submit(run, tc.cmd(m_ios) + ['--version'])
        if m_mac:
            if m_mac == m_ios: futs['macosx'] = futs['iphoneos']
            else: futs['macosx'] = ex.submit(run, tc.cmd(m_mac) + ['--version'])
        rc_dn, txt_dn = futs['dotnet'].result() if 'dotnet' in futs else (1, 'dotnet not found')
        rc_cl, txt_cl = futs['clang'].result() if 'clang' in futs else (1, '')
        rc_ios, txt_ios = futs['iphoneos'].result() if 'iphoneos' in futs else (1, '')
        rc_mac, txt_mac = futs['macosx'].result() if 'macosx' in futs else (1, '')

    add('.NET SDK 10', dn and any(l.startswith('10.') for l in txt_dn.splitlines()),
        txt_dn.splitlines()[-1] if txt_dn else '',
        'https://dotnet.microsoft.com/download/dotnet/10.0 (SDK, x64)',
        label='.NET 10 SDK',
        gui_how='Click "Install missing" to install the .NET 10 SDK automatically.',
        action_kind='setup', url='https://dotnet.microsoft.com/download/dotnet/10.0')
    xl = tc.xlate_exe()
    add('shader translator (dmsh_xlate)', xl.exists(), str(xl),
        'dotnet build dm/gfx/tools/dmsh_xlate -c Release -p:PublishAot=false -o win/build/tools/dmsh_xlate',
        label='Shader translator (dmsh_xlate)',
        gui_how='Built automatically on your first IPA build once the .NET 10 SDK is installed.',
        action_kind='setup')
    nx = tc.nx_extract_exe()
    add('package extractor (nx_extract)', nx.exists(), str(nx),
        'dotnet build dm/tools/nx_extract -c Release -p:PublishAot=false -o win/build/tools/nx_extract',
        label='Package extractor (nx_extract)',
        gui_how='Built automatically on your first IPA build once the .NET 10 SDK is installed.',
        action_kind='setup')

    version = re.search(r'clang version (\d+)', txt_cl)
    add('LLVM clang (20+)', clang and rc_cl == 0 and version and int(version[1]) >= 20,
        (txt_cl.splitlines() or [''])[0],
        'https://github.com/llvm/llvm-project/releases (LLVM-*-win64.exe), or set "llvm" in the Toolchain dialog / %LOCALAPPDATA%\\NXNative\\toolchain.json',
        label='LLVM Clang 20+',
        gui_how='Click "Install missing" to install LLVM, or set the LLVM folder in the Tool paths panel above.',
        action_kind='setup', url='https://github.com/llvm/llvm-project/releases')
    lld = tc.llvm_tool('ld64.lld')
    add('ld64.lld (LLVM Mach-O linker)', lld, str(lld or ''),
        'ships with LLVM for Windows (bin/ld64.lld.exe)',
        label='LLVM Mach-O linker (ld64.lld)',
        gui_how='Included with LLVM. Click "Install missing" to install LLVM.',
        action_kind='setup', url='https://github.com/llvm/llvm-project/releases')

    sdk = tc.ios_sdk()
    ver, build = tc.sdk_settings(sdk) if sdk else ('', '')
    add('iPhoneOS SDK 26+', sdk and ver.split('.')[0].isdigit() and int(ver.split('.')[0]) >= 26,
        f'{sdk} {ver} {build}' if sdk else 'not found',
        'python win/sdk/extract_xip.py <Xcode_26.xip> (Xcode from https://developer.apple.com/download, extracts to %LOCALAPPDATA%\\NXNative\\sdk on Windows), or browse for iPhoneOS.sdk in the Toolchain dialog',
        manual=True,
        label='iPhoneOS SDK 26+ (from Xcode)',
        gui_how='Download Xcode 26 or 27 (.xip) from https://developer.apple.com/download/all/ and click "Extract Xcode.xip…", or browse for iPhoneOS.sdk in the Tool paths panel above.',
        action_kind='extract_xip', url='https://developer.apple.com/download/all/')

    ios_ok = bool(m_ios and ml_ios and rc_ios == 0)
    mac_ok = bool(m_mac and ml_mac and rc_mac == 0)
    ios_info = (txt_ios.splitlines() or [str(m_ios or 'not found')])[0]
    mac_info = (txt_mac.splitlines() or [str(m_mac or 'not found')])[0]
    if ios_ok and mac_ok:
        metal_detail = ios_info or mac_info
    elif ios_ok and not mac_ok:
        metal_detail = f'macosx target missing ({mac_info})'
    elif not ios_ok and mac_ok:
        metal_detail = f'iphoneos target missing ({ios_info})'
    else:
        metal_detail = ios_info if ios_info != 'not found' else mac_info
    add('Metal compiler', ios_ok and mac_ok, metal_detail,
        'Metal Developer Tools for Windows: https://developer.apple.com/download/all/?q=metal%20developer%20tools%20for%20windows (Apple ID), or set "metal_tools"',
        manual=True,
        label='Metal Developer Tools for Windows',
        gui_how='Install Metal Developer Tools for Windows from https://developer.apple.com/download/all/?q=metal%20developer%20tools%20for%20windows, then click "Re-check".',
        action_kind='url', url='https://developer.apple.com/download/all/?q=metal%20developer%20tools%20for%20windows')

    for tool, how, req, lbl, gui_how, url in (
        ('spirv-cross', 'Vulkan SDK for Windows (https://vulkan.lunarg.com) or https://github.com/KhronosGroup/SPIRV-Cross/releases; or set "spirv_cross_dir"', True,
         'SPIRV-Cross (shader compiler)', 'Click "Install missing" to install the Vulkan SDK, or configure a custom path in win/toolchain.json.',
         'https://vulkan.lunarg.com/sdk/home#windows'),
        ('zstd', 'https://github.com/facebook/zstd/releases (zstd-*-win64.zip); or set "zstd_dir"', True,
         'Zstandard (zstd)', 'Click "Install missing" to install Zstandard, or configure a custom path in win/toolchain.json.',
         'https://github.com/facebook/zstd/releases'),
        ('glslang', 'Vulkan SDK for Windows; only OpenGL games need it', False,
         'glslang (optional, OpenGL games)', 'Optional (only OpenGL games need it). Click "Install missing" to install the Vulkan SDK.',
         'https://vulkan.lunarg.com/sdk/home#windows'),
        ('glslangValidator', 'Vulkan SDK for Windows; only OpenGL games need it', False,
         'glslangValidator (optional, OpenGL games)', 'Optional (only OpenGL games need it). Click "Install missing" to install the Vulkan SDK.',
         'https://vulkan.lunarg.com/sdk/home#windows'),
    ):
        p = tc.tool_on_path(tool)
        add(tool, p, str(p or 'not found'), how, required=req, label=lbl, gui_how=gui_how, action_kind='setup', url=url)
    f = tc.std_font()
    add('standard font (STD_FONT)', f, str(f or ''),
        'any TTF with broad Unicode coverage; set STD_FONT or "std_font"',
        label='System Unicode font',
        gui_how='No standard Unicode TTF font was found. Configure a custom font path in win/toolchain.json.')
    return out


def _spec_ok(m):
    try: return importlib.util.find_spec(m) is not None
    except (ImportError, ValueError): return False


def clear_caches():
    importlib.invalidate_caches()
    tc._TOOL_CACHE.clear()
    tc._SDK_CACHE.clear()
    tc._VULKAN_CACHE = None


def print_report(res):
    for r in res:
        req = r.get('required', True)
        mark = 'ok ' if r['ok'] else ('MISSING' if req else 'missing (optional)')
        print(f'[{mark}] {r["name"]}: {r.get("detail", "")}')
        if not r['ok'] and r.get('how'): print(f'         get it: {r["how"]}')
    bad = [r for r in res if r.get('required', True) and not r['ok']]
    print(f'\n{len(bad)} required item(s) missing' if bad else '\neverything a build needs is there')
    return 1 if bad else 0


def main():
    try:
        res = checks()
    except tc.ToolchainConfigError as e:
        if '--json' in sys.argv:
            print(json.dumps([{
                'name': 'toolchain.json',
                'label': 'Toolchain configuration (win/toolchain.json)',
                'ok': False,
                'detail': str(e),
                'how': 'Fix win/toolchain.json (escape Windows backslashes as \\\\ or use forward slashes /)',
                'gui_how': 'Fix the syntax error in win/toolchain.json (escape backslashes as \\\\ or use forward slashes /), then click "Re-check".',
                'required': True,
                'manual': False,
            }], indent=1))
        else:
            print(f'[RED] {e}', file=sys.stderr)
        return 1
    if '--json' in sys.argv: print(json.dumps(res, indent=1)); return 0 if all(r['ok'] for r in res if r['required']) else 1
    return print_report(res)


if __name__ == '__main__':
    sys.exit(main())
