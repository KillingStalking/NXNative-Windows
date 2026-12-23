#!/usr/bin/env python3
# NXNative Windows Builder: a window for win/build_ipa_windows.py. Pick the game's NSP / XCI files (base, update, DLC) and prod.keys, press Build IPA.
# It runs the same pipeline as the command line (python win/build_ipa_windows.py <folder> -k <keys> --progress json) with the pipeline's defaults
# (app name, bundle ID org.nxnativewindows.<title ID>, language, frame-rate counter) and shows its JSON progress events.
# The pipeline packs every game file in one folder; when the picked files share their folder with other games' files, they are hard-linked (copied on another drive)
# into a folder of their own first. Start: double-click Build-IPA-GUI.bat in the repository root, or this file (pythonw).
import copy, json, math, os, queue, re, shutil, signal, subprocess, sys, threading, time, tkinter as tk, traceback, webbrowser
from pathlib import Path
from tkinter import ttk, filedialog, messagebox, font as tkfont

URL_RE = re.compile(r'https?://[^\s<>"\')]+')

WIN = Path(__file__).resolve().parent
REPO = WIN.parent
sys.path.insert(0, str(WIN))
import library
import freshness
STATE = Path(os.environ['LOCALAPPDATA']) / 'NXNative' if os.environ.get('LOCALAPPDATA') else WIN / 'build/gui'
SETTINGS = STATE / 'settings.json'
GAME_EXT = library.EXTENSIONS
LANGUAGES = ('Auto', 'en-US', 'en-GB', 'ja', 'fr', 'de', 'es', 'it', 'nl', 'pt', 'ru', 'ko', 'zh-Hans', 'zh-Hant')
PSO_TARGETS = ('Auto', '26.0', '27.0')
MAX_LOG_LINES = 2000
PUMP_MAX_ITEMS = 500

# ---- theme: black and pink ----
BG, CARD, FIELD, FIELD_HI, BORDER = '#09090c', '#131318', '#1b1b22', '#25252f', '#6c6c80'
TEXT, MUTED, FAINT = '#f6f4f8', '#a19eaf', '#9591a3'
PINK, PINK_HI, PINK_LO, PINK_ACT, PINK_DEEP = '#ff2e88', '#ff63a8', '#c71361', '#d4186a', '#2a0d1d'
FOCUS_COLOR = PINK_HI
FOCUS_THICKNESS = 2
GRAD = ((0xcf, 0x16, 0x66), (0xc7, 0x13, 0x61))       # the Build button: pink with a slight fall-off, no second hue
GRAD_HI = ((0xd4, 0x18, 0x6a), (0xcc, 0x14, 0x64))
OK, BAD = '#46e0a0', '#ff5c7a'
WARN, WARN_LO, WARN_ACT, INFO = '#ffb347', '#9a4f00', '#854300', '#7cc4ff'
RES_BG, RES_OUTLINE = '#0f1a15', '#2d8a62'
ERR_BG, ERR_BG_HI, ERR_OUTLINE = '#1c1015', '#29161d', '#d94866'
WARN_BG, WARN_OUTLINE = '#1c170f', '#c9962c'
CAP_BG, DROP_BG, DROP_OUTLINE, LOG_BG = '#1b111c', '#16161c', '#6c6c80', '#0d0d11'
DISABLED_FG, DISABLED_BG, DISABLED_OUTLINE = '#666375', '#14141a', '#3c3c4a'
SCROLL_THUMB, SCROLL_ARROW = '#626275', TEXT
FONT = 'Segoe UI Variable Text'
FONT_D = 'Segoe UI Variable Display'
MONO = 'Cascadia Mono'
STAGE_NAMES = {'rewrite': 'Rewriting game code', 'IPA pack': 'Packing the IPA', 'app build': 'Building the app'}


def console_python():
    """python.exe beside this pythonw.exe: the build's output must come through a pipe, and no console window opens (CREATE_NO_WINDOW)"""
    exe = Path(sys.executable)
    if exe.name.lower() == 'pythonw.exe' and (exe.parent / 'python.exe').exists(): return str(exe.parent / 'python.exe')
    return str(exe)


def load_settings():
    try: return json.loads((SETTINGS if SETTINGS.exists() else WIN / 'gui_settings.json').read_text(encoding='utf-8'))
    except (OSError, ValueError): return {}


def save_settings(d):
    try: library.save(SETTINGS, d)
    except OSError: pass


def title_id(files):
    return next((m.group(1).upper() for f in files if (m := re.search(r'\[([0-9A-Fa-f]{16})\]', Path(f).name))), None)


def format_prebuild_mods_status(mods_enabled, explicit_path, active_dir, info=None):
    """Format pre-build mod status text and foreground color in plain language."""
    if not mods_enabled:
        return 'Mods are disabled for this build.', MUTED
    if explicit_path and not active_dir:
        return f'Caution: mods folder not found: {explicit_path}', WARN
    if not active_dir:
        return 'Mods: none detected (auto-detects a mods/ folder beside your game files)', FAINT
    if info is None:
        return f'Mods folder: {active_dir}', MUTED
    pfs = info.get('patches') or []
    rds = info.get('romfs') or []
    names = info.get('names') or []
    issues = info.get('issues') or []
    if issues:
        counts = []
        if pfs: counts.append(f'{len(pfs)} code patch(es)')
        if rds: counts.append(f'{len(rds)} RomFS folder(s)')
        found_str = f' ({", ".join(counts)})' if counts else ''
        lines = [f'Caution: {len(issues)} mod issue(s) found in {active_dir}{found_str}']
        for it in issues[:2]:
            lines.append(f'  • {it["file"]}: {it["message"]}')
        if len(issues) > 2:
            lines.append(f'  • +{len(issues) - 2} more issue(s)')
        return '\n'.join(lines), WARN
    if pfs:
        summary = f'{len(pfs)} code patch(es), {len(rds)} RomFS folder(s)' if rds else f'{len(pfs)} code patch(es)'
        return f'Mods found in {active_dir}: {", ".join(names)} ({summary}) — build IDs will be verified during build', TEXT
    if rds:
        return f'RomFS mods found in {active_dir}: {", ".join(names)} ({len(rds)} RomFS folder(s))', TEXT
    return f'Mods folder {active_dir} contains no .ips (in exefs/), .pchtxt, or romfs/ mods yet', MUTED


def format_postbuild_mods_summary(report):
    """Format a concise post-build mod summary block for the Ready result card, or None if no mods were used."""
    if not isinstance(report, dict):
        return None
    items = report.get('items') or []
    romfs_dirs = int(report.get('romfs_dirs') or 0)
    if not items and not romfs_dirs:
        return None
    applied_files = int(report.get('applied_files') or 0)
    skipped_files = int(report.get('skipped_files') or 0)
    partial_files = int(report.get('partial_files') or 0)
    applied_patches = int(report.get('applied_patches') or 0)
    skipped_patches = int(report.get('skipped_patches') or 0)
    issue_items = [it for it in items if it.get('status') in ('skipped', 'partial') or it.get('reasons')]
    if issue_items or skipped_files or partial_files or skipped_patches:
        n_issue = len(issue_items) or (skipped_files + partial_files)
        parts = [f'{applied_patches} code patch(es) applied' + (f' ({applied_files} file(s))' if applied_files else '')]
        parts.append(f'{n_issue} mod file(s) skipped' if not partial_files else f'{n_issue} mod file(s) skipped/partial')
        if romfs_dirs:
            parts.append(f'{romfs_dirs} RomFS folder(s)')
        lines = ['Mods: ' + '  ·  '.join(parts)]
        for it in issue_items[:3]:
            reasons = it.get('reasons') or []
            r_text = '; '.join(r.get('message') or r.get('code') or 'skipped' for r in reasons[:2]) or 'skipped'
            lines.append(f'  • {it.get("file", "mod")}: {r_text}')
        if len(issue_items) > 3:
            lines.append(f'  • +{len(issue_items) - 3} more — open Show details for the full log')
        return '\n'.join(lines), WARN
    parts = []
    if applied_files or applied_patches:
        parts.append(f'{applied_patches} code patch(es) applied ({applied_files} file(s))')
    if romfs_dirs:
        parts.append(f'{romfs_dirs} RomFS folder(s)')
    if not parts:
        return None
    return 'Mods applied: ' + '  ·  '.join(parts), OK


def dark_title_bar(win):
    """Windows 11: a dark caption on the window's black, with a pink border (DWM attributes); ignored elsewhere"""
    if os.name != 'nt': return
    try:
        import ctypes
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        for attr, val in ((20, 1), (35, 0x000C0909), (34, 0x00882EFF), (36, 0x00F8F4F6)):   # dark mode, caption #09090c, border #ff2e88, caption text (BGR)
            v = ctypes.c_int(val); ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
    except Exception: pass


def enable_file_drop(win, callback):
    """Enable native Windows Explorer drag-and-drop (WM_DROPFILES) via ctypes with no third-party packages."""
    if os.name != 'nt': return
    try:
        import ctypes
        from ctypes import wintypes
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        GWLP_WNDPROC = -4
        WM_DROPFILES = 0x0233
        LRESULT = ctypes.c_ssize_t
        WPARAM = ctypes.c_size_t
        LPARAM = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

        set_wl = getattr(user32, 'SetWindowLongPtrW', user32.SetWindowLongW)
        set_wl.restype = ctypes.c_ssize_t
        set_wl.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        call_wp = user32.CallWindowProcW
        call_wp.restype = LRESULT
        call_wp.argtypes = [ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
        shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
        shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
        shell32.DragQueryFileW.restype = wintypes.UINT
        shell32.DragFinish.argtypes = [ctypes.c_void_p]

        old_proc = [0]
        def _wndproc(h, msg, wp, lp):
            if msg == WM_DROPFILES:
                hdrop = ctypes.c_void_p(wp)
                n = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
                paths = []
                for i in range(n):
                    sz = shell32.DragQueryFileW(hdrop, i, None, 0)
                    buf = ctypes.create_unicode_buffer(sz + 1)
                    shell32.DragQueryFileW(hdrop, i, buf, sz + 1)
                    paths.append(buf.value)
                shell32.DragFinish(hdrop)
                if paths: win.after(0, lambda ps=paths: callback(ps))
                return 0
            return call_wp(old_proc[0], h, msg, wp, lp)

        cb = WNDPROC(_wndproc)
        win._nxw_drop_cb = cb   # keep reference alive for window lifetime
        old_proc[0] = set_wl(hwnd, GWLP_WNDPROC, ctypes.cast(cb, ctypes.c_void_p).value)
        shell32.DragAcceptFiles(hwnd, True)
    except Exception:
        pass


def build_cli_args(folder, keys='', is_nup=False, out='', split=False, iml=True,
                   app_name='', lang='Auto', bundle_id='', show_fps=True, icon='',
                   mods_dir='', pso_ios_min='Auto', clean_obj=False,
                   build_root='', work_dir='', shader_files=False, aoc_dir='',
                   program='', package='', needs_keys=None, mods_selected=None,
                   delete_extracted=False):
    """Build the argv list for win/build_ipa_windows.py from GUI options (pure helper for tests & GUI)."""
    cmd = [console_python(), '-u', str(WIN / 'build_ipa_windows.py'), str(folder), '--progress', 'json']
    emit_keys = bool(keys) and (not is_nup if needs_keys is None else bool(needs_keys))
    if emit_keys: cmd += ['-k', str(keys)]
    if out: cmd += ['-o', str(out)]
    if split: cmd += ['--romfs', 'separate']
    if shader_files: cmd += ['--shader-files']
    cmd += ['--entitlements' if iml else '--no-entitlements']
    if app_name.strip(): cmd += ['--app-name', app_name.strip()]
    if lang and lang != 'Auto': cmd += ['-l', lang]
    if bundle_id.strip(): cmd += ['--bundle-id', bundle_id.strip()]
    cmd += ['--show-fps' if show_fps else '--no-show-fps']
    if icon.strip(): cmd += ['--icon', icon.strip()]
    if mods_dir.strip(): cmd += ['--mods', mods_dir.strip()]
    if mods_selected is not None: cmd += ['--mods-list', json.dumps(list(mods_selected))]
    if pso_ios_min and pso_ios_min != 'Auto': cmd += ['--pso-ios-min', pso_ios_min]
    if work_dir.strip(): cmd += ['--work-dir', work_dir.strip()]
    elif build_root.strip(): cmd += ['--build-root', build_root.strip()]
    if aoc_dir.strip(): cmd += ['--aoc-dir', aoc_dir.strip()]
    prog_s = '' if program is None else str(program).strip()
    if prog_s: cmd += ['--program', prog_s]
    if package.strip(): cmd += ['-p', package.strip()]
    if clean_obj: cmd += ['--clean-obj']
    if delete_extracted and not split: cmd += ['--no-keep-extracted']
    return cmd


def validate_launch_options(*, is_nup=False, build_root='', work_dir='', aoc_dir='', program=''):
    """Validate Advanced options before launching win/build_ipa_windows.py. Returns (title, message) or None."""
    wd = work_dir.strip()
    br = build_root.strip()
    if wd:
        p = Path(wd)
        if p.exists() and not p.is_dir():
            return ('Work dir', f'The configured Work Dir is a file, not a folder:\n{wd}')
        if not p.is_dir() and not p.parent.is_dir():
            return ('Work dir', f'The parent folder for Work Dir does not exist:\n{p.parent}\n\nReconnect the drive or choose another folder in Advanced options.')
    elif br:
        if not Path(br).is_dir():
            return ('Builds folder', f'The configured Builds Folder does not exist:\n{br}\n\nReconnect the drive or choose another folder in Advanced options.')
    aoc = aoc_dir.strip()
    if aoc:
        if not is_nup:
            return ('DLC folder', 'DLC folder (--aoc-dir) is only supported for Switch 2 .nup inputs.')
        if not Path(aoc).is_dir():
            return ('DLC folder', f'The selected DLC folder does not exist:\n{aoc}')
    prog_s = '' if program is None else str(program).strip()
    if prog_s:
        try:
            val = int(prog_s)
        except ValueError:
            val = -1
        if val < 0:
            return ('Program index', 'Program index (--program) must be a non-negative integer (e.g. 0, 1, 2).')
    return None


def parse_capture_ipa(msg):
    """Extract (ipa_path, device_folder, dest_dir) from win/build_ipa_windows.py's device_capture message, or None."""
    m = re.search(r'Sideload\s+(.+?-capture\.ipa)\s+and run', msg)
    if not m: return None
    ipa = m.group(1).strip()
    m2 = re.search(r'Copy\s+"([^"]+)"\s+to\s+(.+?)\.\s*3\)', msg)
    return ipa, (m2.group(1) if m2 else ''), (m2.group(2).strip() if m2 else '')


def select_root_error(red_errors, generic_errors=(), fallback=''):
    """Return the first [RED] root-cause error, else the first generic error, else fallback."""
    for seq in (red_errors or (), generic_errors or ()):
        for line in seq:
            cleaned = re.sub(r'^\[RED\]\s*', '', str(line).strip())
            if cleaned:
                return cleaned
    return fallback


def resolve_logs_dir(build_dir='', game_dir='', title_id=''):
    """Resolve the best existing logs directory: <build_dir>/logs, else <game_dir>/<title_id>_build/logs, else parent build/game folder, else None."""
    candidates = []
    if build_dir:
        bd = Path(build_dir)
        candidates.append(bd / 'logs')
    if game_dir and title_id:
        candidates.append(Path(game_dir) / f'{title_id}_build' / 'logs')
    if build_dir:
        candidates.append(Path(build_dir))
    if game_dir and title_id:
        candidates.append(Path(game_dir) / f'{title_id}_build')
    if game_dir:
        candidates.append(Path(game_dir))
    for p in candidates:
        try:
            if p.is_dir():
                return p
        except OSError:
            continue
    return None


def redact_home_paths(text, home=None):
    """Redact user home directory paths from diagnostic text before sharing."""
    if not text:
        return ''
    out = str(text)
    home_str = str(Path.home()) if home is None else str(home)
    if home_str:
        norm = home_str.rstrip('/\\')
        if norm:
            pat = re.sub(r'[/\\]+', r'[/\\\\]+', re.escape(norm))
            out = re.sub(pat, '<HOME>', out, flags=re.IGNORECASE)
    out = re.sub(r'([A-Za-z]:[/\\]+Users[/\\]+)[^/\\\s"\':]+', r'\1<USER>', out, flags=re.IGNORECASE)
    out = re.sub(r'(/(?:home|Users)/)[^/\s"\':]+', r'\1<USER>', out)
    return out


def format_diagnostics(root_error='', exit_code=None, stage='', doctor_results=None,
                       recent_lines=None, logs_dir='', home=None):
    """Format copyable build diagnostics with user home paths redacted."""
    parts = ['NXNative for Windows — Build Diagnostics']
    parts.append(f'Error: {root_error.strip()}' if root_error and str(root_error).strip() else 'Error: (none)')
    if exit_code is not None:
        parts.append(f'Exit code: {exit_code}')
    if stage:
        parts.append(f'Failing stage: {stage}')
    if logs_dir:
        parts.append(f'Logs folder: {logs_dir}')
    if doctor_results:
        parts.append('')
        parts.append('Toolchain:')
        for r in doctor_results:
            ok = bool(r.get('ok'))
            req = r.get('required', True)
            mark = 'ok' if ok else ('MISSING' if req else 'missing (optional)')
            name = r.get('name', '')
            detail = r.get('detail', '')
            parts.append(f'  [{mark}] {name}' + (f': {detail}' if detail else ''))
    lines = [str(ln).rstrip() for ln in (recent_lines or ()) if str(ln).strip()]
    if lines:
        parts.append('')
        parts.append('Recent log lines:')
        for ln in lines[-30:]:
            parts.append('  ' + ln)
    return redact_home_paths('\n'.join(parts), home=home)


def match_error_hint(error_text):
    """Map common build failures (missing nsz, invalid prod.keys, missing toolchain) to an inline recovery action."""
    if not error_text:
        return None
    low = str(error_text).casefold()
    if ('pip install nsz' in low or 'need the nsz tool' in low
            or ('nsz' in low and any(k in low for k in ('not found', 'missing', 'no --keys', '5.0 or later', 'no module named', 'install')))):
        return {
            'action': 'install_nsz',
            'label': 'Install nsz',
            'hint': 'Compressed NSZ / XCZ files need the optional nsz Python package.',
        }
    if ('prod.keys' in low or 'master_key' in low or 'master key' in low
            or 'titlekey' in low or 'title key' in low or 'keyset' in low
            or 'missing key' in low or 'invalid key' in low or 'keys are older than the game' in low):
        return {
            'action': 'pick_keys',
            'label': 'Choose prod.keys',
            'hint': 'Select an up-to-date prod.keys file dumped from your own Switch.',
        }
    if ('missing on this pc' in low or 'win/doctor.py' in low or 'win\\doctor.py' in low
            or 'metal compiler' in low or 'metaltoolchain' in low
            or 'iphoneos sdk' in low or 'iphoneos.sdk' in low
            or 'dmsh_xlate' in low or 'nx_extract' in low
            or (any(t in low for t in ('toolchain', 'ld64.lld', 'spirv-cross', 'llvm', 'clang', 'dotnet'))
                and any(k in low for k in ('missing', 'not found', 'does not run')))):
        return {
            'action': 'open_doctor',
            'label': 'Open Toolchain Check',
            'hint': 'One or more required build tools are missing. Open Toolchain Check to install or configure them.',
        }
    return None


def parse_romfs_event(ev):
    """Extract (path, size, bundle_id) from a structured 'romfs' build event, or None."""
    if not isinstance(ev, dict) or ev.get('ev') != 'romfs': return None
    path = ev.get('path')
    if not isinstance(path, str) or not path.strip(): return None
    size = ev.get('size')
    size = size if isinstance(size, int) and not isinstance(size, bool) and size >= 0 else None
    bundle_id = ev.get('bundle_id') if isinstance(ev.get('bundle_id'), str) else ''
    return path.strip(), size, bundle_id


def format_result_summary(out_ipa, *, split=False, iml=True, romfs_path=None, romfs_size=None):
    """Format (path_text, hint_text) for the GUI result card with split RomFS and entitlement guidance."""
    is_split = bool(split or romfs_path)
    if is_split:
        if romfs_path:
            size_note = f' ({human(romfs_size)})' if isinstance(romfs_size, int) and romfs_size > 0 else ''
            path_text = f'IPA: {out_ipa}\nRomFS: {romfs_path}{size_note}'
            name = romfs_path.replace('\\', '/').rsplit('/', 1)[-1]
            if name.lower() != 'romfs.img':
                copy_step = f"Then copy {name} into the app's Documents folder and rename it to romfs.img (Apple Devices > Files, or the iOS Files app)."
            else:
                copy_step = "Then copy RomFS.img into the app's Documents folder as romfs.img (Apple Devices > Files, or the iOS Files app)."
        else:
            path_text = f'IPA: {out_ipa}'
            copy_step = "Then copy RomFS.img into the app's Documents folder as romfs.img (Apple Devices > Files, or the iOS Files app)."
        if iml:
            signer = 'Install the IPA with Impactor or AltStore Classic 2.2+ (Sideloadly strips increased-memory-limit and can cause ~3.3 GB crashes).'
        else:
            signer = 'Sign and install the IPA with Impactor, AltStore Classic 2.2+, or another sideloader.'
        return path_text, f'{signer}\n{copy_step}'
    if iml:
        hint = 'Sign and install with Impactor or AltStore Classic 2.2+ to preserve increased-memory-limit (Sideloadly strips it).'
    else:
        hint = 'Sign and install the IPA on your iPhone or iPad (Impactor, AltStore Classic 2.2+, or another sideloader).'
    return str(out_ipa), hint


def mix(a, b, t): return '#%02x%02x%02x' % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))
def human(n): return f'{n / 2**30:.2f} GB' if n >= 2**30 else f'{n / 2**20:.0f} MB'


def duration(seconds):
    if seconds is None: return '—'
    return f'{int(seconds) // 60}:{int(seconds) % 60:02d}'


def focus_style(bg=BG, thickness=FOCUS_THICKNESS):
    return dict(highlightthickness=thickness, highlightbackground=bg, highlightcolor=FOCUS_COLOR)


def scroll_into_view_fraction(widget_top, widget_bottom, content_height, view_top_frac, view_bottom_frac, pad=16):
    """Return a Canvas.yview_moveto fraction to bring [widget_top, widget_bottom] into view, or None if already visible."""
    if content_height <= 0 or (view_top_frac <= 0.0 and view_bottom_frac >= 1.0):
        return None
    view_top = view_top_frac * content_height
    view_bottom = view_bottom_frac * content_height
    view_height = view_bottom - view_top
    if view_height <= 0 or content_height <= view_height:
        return None
    max_top = max(0.0, content_height - view_height)
    if widget_top - pad < view_top:
        target_top = max(0.0, widget_top - pad)
    elif widget_bottom + pad > view_bottom:
        target_top = min(widget_top - pad, widget_bottom + pad - view_height)
        target_top = max(0.0, min(max_top, target_top))
    else:
        return None
    if abs(target_top - view_top) < 1e-6:
        return None
    return max(0.0, min(1.0, target_top / content_height))


class AccessibleDialog(tk.Toplevel):
    """Transient secondary dialog with Escape dismissal, initial focus, and opener focus restoration."""
    def __init__(self, master, title='', geometry=None, minsize=None, bg=BG, on_close=None):
        opener = None
        try:
            opener = master.focus_get()
        except (KeyError, tk.TclError):
            opener = None
        super().__init__(master)
        self._opener = opener
        self._on_close_cb = on_close
        self._closed = False
        try:
            if master.state() != 'withdrawn':
                self.transient(master)
        except tk.TclError:
            pass
        if title:
            self.title(title)
        if bg is not None:
            self.configure(bg=bg)
        if geometry:
            self.geometry(geometry)
        if minsize:
            self.minsize(*minsize)
        dark_title_bar(self)
        self.bind('<Escape>', self.close)
        self.protocol('WM_DELETE_WINDOW', self.close)

    def set_initial_focus(self, widget):
        def _focus():
            if not self._closed and self.winfo_exists() and widget is not None and widget.winfo_exists():
                try:
                    widget.focus_set()
                except tk.TclError:
                    pass
        self.after_idle(_focus)

    def close(self, event=None):
        if self._closed:
            return 'break'
        self._closed = True
        if self._on_close_cb is not None:
            try:
                self._on_close_cb()
            except Exception:
                pass
        if self.winfo_exists():
            self.destroy()
        opener = self._opener
        if opener is not None:
            try:
                if opener.winfo_exists():
                    opener.focus_set()
            except tk.TclError:
                pass
        return 'break'


def rounded(c, x1, y1, x2, y2, r, **kw):
    r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return c.create_polygon(pts, smooth=True, **kw)


# ---- font-metric sizing & reflow helpers ----
def _tk_font(widget, font_spec):
    """Return a per-root cached tkinter.font.Font for a (family, size[, style]) tuple."""
    root = widget._root()
    cache = getattr(root, '_nxw_fonts', None)
    if cache is None:
        cache = {}
        root._nxw_fonts = cache
    key = tuple(font_spec) if isinstance(font_spec, (list, tuple)) else (font_spec,)
    if key not in cache:
        family = key[0]
        size = int(key[1]) if len(key) > 1 else 9
        style = str(key[2]).lower() if len(key) > 2 else ''
        cache[key] = tkfont.Font(
            root=root, family=family, size=size,
            weight='bold' if 'bold' in style else 'normal',
            slant='italic' if 'italic' in style else 'roman',
            underline='underline' in style,
        )
    return cache[key]


def measure_text(widget, text, font_spec):
    """Measure rendered text (width, linespace) in pixels using tkinter.font.Font."""
    f = _tk_font(widget, font_spec)
    return f.measure(text), f.metrics('linespace')


def font_linespace(widget, font_spec):
    """Return the rendered line height in pixels for font_spec."""
    return _tk_font(widget, font_spec).metrics('linespace')


def ghost_size(text_w, line_h, min_height=32, pad_x=28, pad_y=14):
    """Pure sizing formula for Ghost outline buttons from measured text metrics."""
    h = max(min_height, int(math.ceil(line_h)) + pad_y)
    w = int(math.ceil(text_w)) + max(pad_x, h)
    return w, h


def box_size(text_w, line_h, min_w=34, min_h=34, pad_x=12, pad_y=10, square=False):
    """Pure sizing formula for Badge and logo boxes from measured text metrics."""
    w = max(min_w, int(math.ceil(text_w)) + pad_x)
    h = max(min_h, int(math.ceil(line_h)) + pad_y)
    if square:
        side = max(w, h)
        return side, side
    return w, h


def build_button_height(line_h, min_height=58, pad_y=24):
    """Pure sizing formula for BuildButton height from its tallest label line height."""
    return max(min_height, int(math.ceil(line_h)) + pad_y)


def pill_size(text_w, line_h, min_height=30, dot_size=8, pad_left=14, dot_gap=8, pad_right=14, pad_y=10):
    """Pure sizing formula for the header status pill: returns (w, h, dot_d, text_x)."""
    h = max(min_height, int(math.ceil(line_h)) + pad_y)
    dot_d = max(dot_size, int(round(h * 0.27)))
    text_x = pad_left + dot_d + dot_gap
    w = text_x + int(math.ceil(text_w)) + pad_right
    return w, h, dot_d, text_x


def drop_metrics(width, plus_h, title_w, title_h, sub_w, sub_h, min_height=118):
    """Pure sizing and vertical layout formula for the drag-and-drop canvas."""
    wrap = max(120, int(width) - 48)
    title_lines = max(1, int(math.ceil(title_w / wrap)))
    sub_lines = max(1, int(math.ceil(sub_w / wrap)))
    circle_d = max(34, int(math.ceil(plus_h)) + 10)
    top_pad = 18
    circle_y1 = top_pad
    circle_y2 = circle_y1 + circle_d
    plus_y = circle_y1 + circle_d // 2
    gap1 = max(12, int(round(title_h * 0.6)))
    title_y = circle_y2 + gap1
    gap2 = max(6, int(round(sub_h * 0.4)))
    sub_y = title_y + int(math.ceil(title_lines * title_h)) + gap2
    bottom_pad = 18
    height = max(min_height, sub_y + int(math.ceil(sub_lines * sub_h)) + bottom_pad)
    return {
        'wrap': wrap,
        'circle_d': circle_d,
        'circle_y1': circle_y1,
        'circle_y2': circle_y2,
        'plus_y': plus_y,
        'gap2': gap2,
        'title_y': title_y,
        'sub_y': sub_y,
        'bottom_pad': bottom_pad,
        'height': height,
    }


def treeview_rowheight(line_h, min_height=39, pad_y=16):
    """Pure sizing formula for Games.Treeview rowheight from (FONT, 10) line height."""
    return max(min_height, int(math.ceil(line_h)) + pad_y)


def bind_wrap(container, label, pad=0, min_width=120):
    """Bind dynamic wraplength on label to container width, guarding against redundant configure calls."""
    def _update(e=None):
        if not label.winfo_exists() or not container.winfo_exists():
            return
        width = e.width if e is not None else container.winfo_width()
        if width <= 1 and e is None and container.master is not None:
            width = container.master.winfo_width()
        if width <= 1:
            return
        p = pad() if callable(pad) else pad
        wrap = max(min_width, int(width - p))
        if int(float(label.cget('wraplength') or 0)) != wrap:
            label.configure(wraplength=wrap)
    container.bind('<Configure>', _update, add='+')
    _update()
    return _update


def truncate_end(text, max_px, measure, ellipsis='…'):
    """Truncate text with a trailing ellipsis so measure(result) <= max_px."""
    if not text or max_px <= 0:
        return ''
    if measure(text) <= max_px:
        return text
    if measure(ellipsis) > max_px:
        return ''
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if measure(text[:mid].rstrip() + ellipsis) <= max_px:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + ellipsis


def truncate_middle(text, max_px, measure, ellipsis='…'):
    """Truncate each line of text with a middle ellipsis so measure(line) <= max_px."""
    if not text or max_px <= 0:
        return ''
    if '\n' in text:
        return '\n'.join(truncate_middle(line, max_px, measure, ellipsis) for line in text.split('\n'))
    if measure(text) <= max_px:
        return text
    if measure(ellipsis) > max_px:
        return ''
    lo, hi = 0, len(text) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        head_n = mid // 2
        tail_n = mid - head_n
        candidate = (text[:head_n] if head_n else '') + ellipsis + (text[-tail_n:] if tail_n else '')
        if measure(candidate) <= max_px:
            lo = mid
        else:
            hi = mid - 1
    if lo <= 0:
        return ellipsis
    head_n = lo // 2
    tail_n = lo - head_n
    return (text[:head_n] if head_n else '') + ellipsis + (text[-tail_n:] if tail_n else '')


def bind_responsive_text(label, mode='wrap', min_width=120, pad=4, container=None):
    """Keep a tk.Label inside its container via guarded wraplength or middle-ellipsis truncation."""
    label._resp_mode = mode
    label._resp_min = min_width
    label._resp_pad = pad
    label._full_text = label.cget('text')
    label._last_wrap = None
    if mode == 'middle':
        label.configure(width=1)
        label._measure_font = tkfont.Font(root=label, font=label.cget('font'))

    def _apply(width):
        if not label.winfo_exists() or width <= 1:
            return
        if mode == 'wrap':
            avail = max(min_width, width - pad)
            if label._last_wrap is None or abs(avail - label._last_wrap) >= 2:
                label._last_wrap = avail
                label.configure(wraplength=avail)
        else:
            avail = max(0, width - pad)
            rendered = truncate_middle(label._full_text, avail, label._measure_font.measure)
            if rendered != label.cget('text'):
                label.configure(text=rendered)

    label._resp_apply = _apply
    target = container or label
    target.bind('<Configure>', lambda e: _apply(e.width) if e.widget is target else None, add='+')
    return label


def set_responsive_text(label, text, **kw):
    """Update full text on a responsive label and re-render for its current allocated width."""
    label._full_text = text
    if kw:
        label.configure(**kw)
    if getattr(label, '_resp_mode', None) == 'middle':
        w = label.winfo_width()
        if w > 1:
            label._resp_apply(w)
        else:
            label.configure(text=text)
    else:
        label.configure(text=text)


# ---- widgets ----
class Surface(tk.Canvas):
    """A rounded card: the canvas draws the card, self.body (a Frame) holds the content and sets the card's height"""
    def __init__(self, master, pad=18, radius=16, fill=CARD, outline=BORDER, bg=BG):
        super().__init__(master, bg=bg, highlightthickness=0, bd=0, height=10, takefocus=0)
        self.pad, self.radius, self.fill, self.outline, self.outline_width = pad, radius, fill, outline, 1
        self.body = tk.Frame(self, bg=fill)
        self.win = self.create_window(pad, pad, window=self.body, anchor='nw')
        self.bind('<Configure>', self._layout); self.body.bind('<Configure>', self._fit)

    def _layout(self, e=None):
        w, h = self.winfo_width(), self.winfo_height()
        self.delete('card'); self.itemconfigure(self.win, width=max(1, w - 2 * self.pad))
        ow = getattr(self, 'outline_width', 1)
        ins = 2 if ow > 1 else 1
        rounded(self, ins, ins, w - ins, h - ins, self.radius, fill=self.fill, outline=self.outline, width=ow, tags='card'); self.tag_lower('card')

    def _fit(self, e=None):   # the card's height follows its content's requested height (the content of a too-short canvas is unmapped and reports no size)
        if not self.winfo_exists() or not self.body.winfo_exists(): return
        self.body.update_idletasks()
        if not self.winfo_exists() or not self.body.winfo_exists(): return
        h = self.body.winfo_reqheight() + 2 * self.pad
        if int(float(self['height'])) != h: self.configure(height=h)

    @staticmethod
    def fit_all(w):
        if not w.winfo_exists(): return
        for c in w.winfo_children():
            Surface.fit_all(c)
            if isinstance(c, Surface): c._fit()


class Link(tk.Label):
    def __init__(self, master, text, command, color=PINK, bg=CARD, size=9, weight='bold'):
        style = 'bold underline' if weight == 'bold' else 'underline'
        super().__init__(master, text=text, fg=color, bg=bg, font=(FONT, size, style), cursor='hand2',
                         padx=6, pady=4, takefocus=1, **focus_style(bg))
        self.command, self.base, self._focused, self.enabled = command, color, False, True
        self.bind('<Button-1>', self._on_click)
        self.bind('<Enter>', self._on_enter)
        self.bind('<Leave>', self._on_leave)
        self.bind('<FocusIn>', self._on_focus_in)
        self.bind('<FocusOut>', self._on_focus_out)

    def set_color(self, color):
        self.base = color
        self.configure(fg=(PINK_HI if self._focused else self.base) if self.enabled else DISABLED_FG)

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        if not self.enabled:
            self._focused = False
        self.configure(
            fg=(PINK_HI if self._focused else self.base) if self.enabled else DISABLED_FG,
            cursor='hand2' if self.enabled else 'arrow',
            takefocus=1 if self.enabled else 0,
        )

    def _on_click(self, e=None):
        if self.enabled:
            self.command()

    def _on_enter(self, e=None):
        if self.enabled:
            self.configure(fg=PINK_HI)

    def _on_leave(self, e=None):
        if self.enabled:
            self.configure(fg=PINK_HI if self._focused else self.base)

    def _on_focus_in(self, e=None):
        if not self.enabled:
            return
        self._focused = True
        self.configure(fg=PINK_HI)

    def _on_focus_out(self, e=None):
        self._focused = False
        self.configure(fg=self.base if self.enabled else DISABLED_FG)


class Ghost(tk.Canvas):
    """A small rounded outline button"""
    def __init__(self, master, text, command, bg=CARD, height=None):
        self._font = tkfont.Font(root=master, font=(FONT, 9, 'bold'))
        tw = self._font.measure(text)
        lh = self._font.metrics('linespace')
        min_h = 32 if height is None else height
        w_base, h_base = ghost_size(tw, lh, min_height=min_h)
        w = max(w_base, tw + max(32, int(round(lh * 1.8))))
        h = max(h_base, lh + max(12, int(round(lh * 0.75))))
        super().__init__(master, width=w, height=h, bg=bg, highlightthickness=0, cursor='hand2', takefocus=1)
        self.text, self.command, self.hover, self.focused, self.enabled = text, command, False, False, True
        self.bind('<Enter>', lambda e: self.enabled and self._h(True))
        self.bind('<Leave>', lambda e: self.enabled and self._h(False))
        self.bind('<ButtonRelease-1>', lambda e: self.enabled and self.command())
        self.bind('<FocusIn>', lambda e: self.enabled and self._f(True))
        self.bind('<FocusOut>', lambda e: self._f(False))
        self._draw()

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        if not self.enabled:
            self.hover = False
            self.focused = False
        self.configure(cursor='hand2' if self.enabled else 'arrow', takefocus=1 if self.enabled else 0)
        self._draw()

    def _h(self, v):
        if not self.enabled: return
        self.hover = v; self._draw()
    def _f(self, v): self.focused = v; self._draw()
    def _draw(self):
        self.delete('all'); w, h = int(self['width']), int(self['height'])
        if not self.enabled:
            rounded(self, 1, 1, w - 1, h - 1, h // 2, fill=DISABLED_BG, outline=DISABLED_OUTLINE, width=1)
            self.create_text(w // 2, h // 2, text=self.text, fill=DISABLED_FG, font=(FONT, 9, 'bold'))
            return
        ins = 2 if self.focused else 1
        outline = FOCUS_COLOR if self.focused else (PINK if self.hover and self.enabled else BORDER)
        width = FOCUS_THICKNESS if self.focused else 1
        fill = FIELD_HI if (self.hover and self.enabled) else FIELD
        rounded(self, ins, ins, w - ins, h - ins, h // 2, fill=fill, outline=outline, width=width)
        self.create_text(w // 2, h // 2, text=self.text, fill=TEXT if self.enabled else FAINT, font=self._font)


class Badge(tk.Canvas):
    def __init__(self, master, text, bg=CARD, size=34, fill=PINK_DEEP, fg=PINK):
        font = (FONT_D, 8 if len(text) > 2 else 10, 'bold')
        tw, lh = measure_text(master, text, font)
        w, h = box_size(tw, lh, min_w=size, min_h=size)
        super().__init__(master, width=w, height=h, bg=bg, highlightthickness=0, takefocus=0)
        rounded(self, 1, 1, w - 1, h - 1, min(10, h // 3), fill=fill, outline='')
        self.create_text(w // 2, h // 2, text=text, fill=fg, font=font)


class Choice(Surface):
    """A selectable tile: a radio mark, a title and one line; the selected one has a pink outline"""
    def __init__(self, master, title, sub, command):
        super().__init__(master, pad=14, radius=12, fill=FIELD, outline=BORDER, bg=CARD)
        self.configure(takefocus=1)
        self.command, self.selected, self.focused, self.enabled = command, False, False, True
        b = self.body
        self.mark = tk.Canvas(b, width=18, height=18, bg=FIELD, highlightthickness=0, takefocus=0); self.mark.pack(side='left', anchor='n', pady=(1, 0))
        t = tk.Frame(b, bg=FIELD); t.pack(side='left', padx=(10, 0), fill='x', expand=True)
        self._title_lbl = tk.Label(t, text=title, bg=FIELD, fg=TEXT, font=(FONT, 10, 'bold'), anchor='w', justify='left'); self._title_lbl.pack(fill='x')
        self._sub_lbl = tk.Label(t, text=sub, bg=FIELD, fg=MUTED, font=(FONT, 9), anchor='w', justify='left'); self._sub_lbl.pack(fill='x')
        self.title_lbl, self.sub_lbl = self._title_lbl, self._sub_lbl
        bind_responsive_text(self._title_lbl, mode='wrap', min_width=100, pad=2, container=t)
        bind_responsive_text(self._sub_lbl, mode='wrap', min_width=100, pad=2, container=t)
        self._click_widgets = (self, b, self.mark, t, self._title_lbl, self._sub_lbl)
        for w in self._click_widgets:
            w.configure(cursor='hand2'); w.bind('<Button-1>', lambda e: self.enabled and self.command())
        self.bind('<FocusIn>', lambda e: self.enabled and self._f(True)); self.bind('<FocusOut>', lambda e: self._f(False))
        self.select(False)

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        if not self.enabled:
            self.focused = False
        self.configure(takefocus=1 if self.enabled else 0)
        cursor = 'hand2' if self.enabled else 'arrow'
        for w in self._click_widgets:
            w.configure(cursor=cursor)
        self._title_lbl.configure(fg=TEXT if self.enabled else DISABLED_FG)
        self._sub_lbl.configure(fg=MUTED if self.enabled else DISABLED_FG)
        self._render_state()

    def _f(self, v):
        self.focused = v
        self._render_state()

    def _render_state(self):
        if not self.enabled:
            self.outline = DISABLED_OUTLINE
            self.outline_width = 1
        else:
            self.outline = FOCUS_COLOR if self.focused else (PINK if self.selected else BORDER)
            self.outline_width = FOCUS_THICKNESS if self.focused else 1
        self._layout()
        m = self.mark; m.delete('all')
        if not self.enabled:
            m.create_oval(2, 2, 16, 16, outline=DISABLED_OUTLINE, width=1.5)
            if self.selected: m.create_oval(6, 6, 12, 12, fill=DISABLED_FG, outline='')
        else:
            m.create_oval(2, 2, 16, 16, outline=PINK if self.selected else FAINT, width=1.5)
            if self.selected: m.create_oval(6, 6, 12, 12, fill=PINK, outline='')

    def select(self, on):
        self.selected = bool(on)
        self._render_state()


class BuildButton(tk.Canvas):
    """The main action: a pink pill that turns into the build's progress bar while it runs"""
    PAD = 5
    H = 62
    def __init__(self, master, command):
        self._dis_font = tkfont.Font(root=master, font=(FONT, 11, 'bold'))
        self._run_font = tkfont.Font(root=master, font=(FONT, 10, 'bold'))
        self._pct_font = tkfont.Font(root=master, font=(FONT_D, 12, 'bold'))
        self._ready_font = tkfont.Font(root=master, font=(FONT_D, 13, 'bold'))
        lh = max(f.metrics('linespace') for f in (self._dis_font, self._run_font, self._pct_font, self._ready_font))
        self.H = build_button_height(lh, min_height=BuildButton.H)
        lw = self._ready_font.measure('Build IPA')
        super().__init__(master, width=max(220, int(math.ceil(lw)) + self.H + 16), height=self.H, bg=BG, highlightthickness=0, cursor='hand2', takefocus=1)
        self.command, self.hover, self.focused, self.state, self.frac, self.label, self.sub = command, False, False, 'ready', 0.0, 'Build IPA', ''
        self._pulse, self._pulse_id = 0.0, None
        self.bind('<Enter>', lambda e: self._h(True)); self.bind('<Leave>', lambda e: self._h(False))
        self.bind('<FocusIn>', lambda e: self._f(True)); self.bind('<FocusOut>', lambda e: self._f(False))
        self.bind('<ButtonRelease-1>', lambda e: self.state in ('ready', 'done', 'blocked') and self.command()); self.bind('<Configure>', lambda e: self.draw())

    def _h(self, v): self.hover = v; self.draw()
    def _f(self, v): self.focused = v; self.draw()

    def _start_pulse(self):
        if self._pulse_id is None:
            self._pulse_id = self.after(40, self._tick_pulse)

    def _stop_pulse(self):
        if self._pulse_id is not None:
            try: self.after_cancel(self._pulse_id)
            except tk.TclError: pass
            self._pulse_id = None

    def _tick_pulse(self):
        self._pulse_id = None
        if self.state != 'indeterminate' or not self.winfo_exists(): return
        self._pulse = (self._pulse + 0.03) % 1.0
        self.draw()
        self._pulse_id = self.after(40, self._tick_pulse)

    def set(self, state, label=None, frac=None, sub=None):
        self.state = state
        if label is not None: self.label = label
        if frac is not None: self.frac = max(0.0, min(1.0, frac))
        if sub is not None: self.sub = sub
        if state == 'indeterminate': self._start_pulse()
        else: self._stop_pulse()
        self.configure(cursor='hand2' if state in ('ready', 'done', 'blocked') else 'arrow'); self.draw()

    def _pill(self, w, upto, grad):   # fast stadium fill: <= 32 horizontal bands clipped by rounded caps (instead of ~800 per-pixel lines)
        pad = self.PAD
        inner_w = w - 2 * pad
        if inner_w <= 0: return
        h, r = self.H - 2 * pad, (self.H - 2 * pad) / 2
        upto = max(0.0, min(float(inner_w), float(upto)))
        if upto <= 0: return
        x0, y0, y1 = pad, pad, self.H - pad
        left_col = mix(grad[0], grad[1], 0.0)
        right_col = mix(grad[0], grad[1], min(1.0, upto / max(1.0, inner_w)))
        if upto <= h:
            rounded(self, x0, y0, x0 + min(float(inner_w), max(2.0, upto)), y1, h // 2, fill=left_col, outline='')
            return
        self.create_oval(x0, y0, x0 + h, y1, fill=left_col, outline='')
        self.create_oval(x0 + upto - h, y0, x0 + upto, y1, fill=right_col, outline='')
        x_start, x_end = x0 + r, x0 + upto - r
        if x_end > x_start:
            bands = min(24, max(1, int((x_end - x_start) // 16)))
            step = (x_end - x_start) / bands
            for i in range(bands):
                bx1 = x_start + i * step
                bx2 = x_start + (i + 1) * step + 1
                t = ((bx1 + bx2) / 2.0 - x0) / max(1.0, inner_w)
                col = mix(grad[0], grad[1], max(0.0, min(1.0, t)))
                self.create_rectangle(bx1, y0, min(bx2, x_end + 1), y1, fill=col, outline='')

    def draw(self):
        self.delete('all'); w = self.winfo_width()
        pad = self.PAD
        if w < 2 * pad + 4: return
        inner_w = w - 2 * pad
        h = self.H - 2 * pad
        x0, y0, x1, y1 = pad, pad, w - pad, self.H - pad
        dis_f = getattr(self, '_dis_font', None)
        run_f = getattr(self, '_run_font', None)
        pct_f = getattr(self, '_pct_font', None)
        ready_f = getattr(self, '_ready_font', None)
        if self.state == 'disabled':
            rounded(self, x0, y0, x1, y1, h // 2, fill=FIELD, outline=BORDER)
            shown = truncate_end(self.label, max(0, inner_w - 48), dis_f.measure) if dis_f else self.label
            self.create_text(w // 2, self.H // 2, text=shown, fill=FAINT, font=dis_f or (FONT, 11, 'bold'), tags='label')
        elif self.state == 'blocked':
            rounded(self, x0, y0, x1, y1, h // 2, fill=ERR_BG_HI if self.hover else ERR_BG, outline=BAD, width=1.5)
            shown = truncate_end(self.label, max(0, inner_w - 48), dis_f.measure) if dis_f else self.label
            self.create_text(w // 2, self.H // 2, text=shown, fill=TEXT, font=dis_f or (FONT_D, 11, 'bold'), tags='label')
        elif self.state == 'indeterminate':
            rounded(self, x0, y0, x1, y1, h // 2, fill=FIELD, outline=BORDER)
            bar_w = max(h, int(inner_w * 0.28))
            t = 0.5 - 0.5 * math.cos(self._pulse * 2 * math.pi)
            bx = x0 + t * max(0, inner_w - bar_w)
            rounded(self, bx, y0, bx + bar_w, y1, h // 2, fill=PINK_LO, outline='')
            shown = truncate_end(self.label, max(0, inner_w - 80), run_f.measure) if run_f else self.label
            self.create_text(x0 + 24, self.H // 2, text=shown, anchor='w', fill='#ffffff', font=run_f or (FONT, 10, 'bold'), tags='label')
            self.create_text(x1 - 24, self.H // 2, text='…', anchor='e', fill='#ffffff', font=pct_f or (FONT_D, 12, 'bold'), tags='pct')
        elif self.state == 'running':
            rounded(self, x0, y0, x1, y1, h // 2, fill=FIELD, outline=BORDER)
            if self.frac > 0: self._pill(w, max(h, inner_w * self.frac), GRAD)
            pct = f'{int(self.frac * 100)}%'
            if run_f and pct_f:
                pct_w = pct_f.measure(pct)
                avail = max(0, inner_w - 48 - pct_w - 16)
                shown = truncate_end(self.label, avail, run_f.measure)
                self.create_text(x0 + 24, self.H // 2, text=shown, anchor='w', fill='#ffffff', font=run_f, tags='label')
                self.create_text(x1 - 24, self.H // 2, text=pct, anchor='e', fill='#ffffff', font=pct_f, tags='pct')
            else:
                self.create_text(x0 + 24, self.H // 2, text=self.label, anchor='w', fill='#ffffff', font=(FONT, 10, 'bold'), tags='label')
                self.create_text(x1 - 24, self.H // 2, text=pct, anchor='e', fill='#ffffff', font=(FONT_D, 12, 'bold'), tags='pct')
        else:
            self._pill(w, inner_w, GRAD_HI if self.hover else GRAD)
            shown = truncate_end(self.label, max(0, inner_w - 48), ready_f.measure) if ready_f else self.label
            self.create_text(w // 2, self.H // 2, text=shown, fill='#ffffff', font=ready_f or (FONT_D, 13, 'bold'), tags='label')
        if self.focused:
            rounded(self, 2, 2, w - 2, self.H - 2, (self.H - 4) // 2, fill='', outline=FOCUS_COLOR, width=FOCUS_THICKNESS)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title('NXNative for Windows'); self.configure(bg=BG)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w0, h0 = min(860, max(640, sw - 60)), min(920, max(540, sh - 100))
        self.geometry(f'{w0}x{h0}'); self.minsize(640, 480)
        self.s = load_settings()
        self.library = library.Library(STATE / 'library.json')
        self.scan_folders = self._normalize_scan_folders(self.s.get('scan_folders', []))
        self._scan_gen = 0
        self._scanning = False
        self._scan_status = ''
        self._scan_folders_open = False
        self.running_queue = self.queued_job = self.maintenance = self.staging = self.cleaning = self.cancelled = self.stop_queue_on_cancel = self.maint_cancelled = self.updating = False
        self.maint_proc = None
        self.maint_kind = ''
        self.current = self.browser = self._loaded_id = self._last_update = None
        self.stages = []
        self.files = [f for f in self.s.get('files', []) if Path(f).exists()]
        self.keys = self.s.get('keys', '') if Path(self.s.get('keys', '') or '.').is_file() else ''
        self.out = self.s.get('out', '') or ''
        self.app_name_var = tk.StringVar(value=self.s.get('app_name', ''))
        self.lang_var = tk.StringVar(value=self.s.get('lang', 'Auto'))
        self.bundle_id_var = tk.StringVar(value=self.s.get('bundle_id', ''))
        self.show_fps_var = tk.BooleanVar(value=bool(self.s.get('show_fps', True)))
        self.icon_var = tk.StringVar(value=self.s.get('icon', ''))
        self.mods_var = tk.StringVar(value=self.s.get('mods_dir', ''))
        self.pso_min_var = tk.StringVar(value=self.s.get('pso_ios_min', 'Auto'))
        self.build_root_var = tk.StringVar(value=self.s.get('build_root', ''))
        self.work_dir_var = tk.StringVar(value=self.s.get('work_dir', ''))
        self.shader_files_var = tk.BooleanVar(value=bool(self.s.get('shader_files', False)))
        self.msl_external_var = tk.BooleanVar(value=bool(self.s.get('msl_external', False)))
        self.aoc_dir_var = tk.StringVar(value=self.s.get('aoc_dir', ''))
        self.program_var = tk.StringVar(value=str(self.s.get('program', '')))
        self.package_var = tk.StringVar(value=self.s.get('package', ''))
        self.clean_obj_var = tk.BooleanVar(value=False)
        self.delete_extracted_var = tk.BooleanVar(value=bool(self.s.get('delete_extracted', False)))
        self.mods_enabled_var = tk.BooleanVar(value=bool(self.s.get('mods_enabled', True)))
        self.mods_selected = copy.deepcopy(self.s.get('mods_selected'))
        self.mods_order = copy.deepcopy(self.s.get('mods_order'))
        self.achievements_var = tk.BooleanVar(value=bool(self.s.get('achievements', True)))
        self.adv_open = False
        self.dev_open = False
        self.doctor_results = []
        self._doctor_win = None
        self._doctor_box = None
        self._doctor_canvas = None
        self._doctor_list = None
        self._doctor_summary = None
        self._settings_win = None
        self.checking = False
        self.update_result = None
        self._updates_win = None
        self._updates_ui = None
        self._doctor_install_btn = None
        self._doctor_xip_btn = None
        self._cache_win = None
        self._remove_btns = []
        self.last_error = None
        self.current_stage = ''
        self.proc, self.q, self.out_ipa, self.cap_info, self.started, self.n, self.details = None, queue.Queue(), None, None, 0, 1, False
        self._log_buf, self._log_batching = [], False
        self.warn, self.red_errors, self.generic_errors = [], [], []
        self.active_stage, self.build_folder = '', ''
        self.err_logs_dir, self._last_failure = None, None
        self.out_romfs, self.out_romfs_size, self.build_split, self.build_iml = None, None, None, None
        self.mod_report = None
        self._ttk(); self._build(); self._toggle_details(); self._intro(); self._refresh()
        if self.files and (game := self.library.games.get(library.key(self.files))):
            self._apply_options(game['options'])
            self._loaded_id = game['id']
            self.library.sync_selection(self.files)
            self.live.configure(text=game.get('name', ''))
            self._refresh()
        self.after(500, self._tick)
        if self.s.get('check_updates', True): self.after(2400, lambda: self._updates(True))
        threading.Thread(target=self._doctor, daemon=True).start()
        self.after(100, self._pump)
        if self.scan_folders:
            self.after(150, self._start_library_scan)
        self.after(60, lambda: (dark_title_bar(self), enable_file_drop(self, self._on_drop)))
        self.protocol('WM_DELETE_WINDOW', self._close)

    def _ttk(self):
        st = ttk.Style(self); st.theme_use('clam')
        st.configure('Dark.Vertical.TScrollbar', background=SCROLL_THUMB, troughcolor=BG, bordercolor=BG, arrowcolor=SCROLL_ARROW, lightcolor=SCROLL_THUMB, darkcolor=SCROLL_THUMB, gripcount=0)
        st.configure('Dark.TCombobox', fieldbackground=FIELD, background=FIELD_HI, foreground=TEXT, arrowcolor=MUTED, bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER, focuscolor=FOCUS_COLOR)
        st.map('Dark.TCombobox',
               fieldbackground=[('disabled', DISABLED_BG), ('readonly', FIELD)],
               foreground=[('disabled', DISABLED_FG), ('readonly', TEXT)],
               arrowcolor=[('disabled', DISABLED_FG)],
               selectbackground=[('readonly', FIELD)], selectforeground=[('readonly', TEXT)],
               bordercolor=[('disabled', DISABLED_OUTLINE), ('focus', FOCUS_COLOR)],
               lightcolor=[('disabled', DISABLED_OUTLINE), ('focus', FOCUS_COLOR)],
               darkcolor=[('disabled', DISABLED_OUTLINE), ('focus', FOCUS_COLOR)])
        self.option_add('*TCombobox*Listbox.background', FIELD)
        self.option_add('*TCombobox*Listbox.foreground', TEXT)
        self.option_add('*TCombobox*Listbox.selectBackground', PINK_LO)
        self.option_add('*TCombobox*Listbox.selectForeground', '#ffffff')

    # ---- layout ----
    def _build(self):
        outer = tk.Frame(self, bg=BG); outer.pack(fill='both', expand=True)
        self._canvas = tk.Canvas(outer, bg=BG, highlightthickness=0, bd=0, takefocus=0)
        self._sb = ttk.Scrollbar(outer, orient='vertical', command=self._canvas.yview, style='Dark.Vertical.TScrollbar')
        self._canvas.configure(yscrollcommand=self._sb.set)
        self._sb.pack(side='right', fill='y')
        self._canvas.pack(side='left', fill='both', expand=True)

        inner = tk.Frame(self._canvas, bg=BG)
        self._canvas_win = self._canvas.create_window((0, 0), window=inner, anchor='nw')
        wrap = tk.Frame(inner, bg=BG); wrap.pack(fill='both', expand=True, padx=24, pady=(18, 22))
        self._inner = inner

        def _on_canvas_cfg(e):
            self._canvas.itemconfigure(self._canvas_win, width=max(1, e.width))
            self._sync_scroll()

        def _on_wheel(e):
            if e.widget.winfo_toplevel() != self or (hasattr(self, 'log') and e.widget is self.log):
                return
            if self._canvas.yview() == (0.0, 1.0):
                return
            delta = -1 * int(e.delta / 120) if e.delta else 0
            if delta:
                self._canvas.yview_scroll(delta, 'units')

        self._canvas.bind('<Configure>', _on_canvas_cfg)
        inner.bind('<Configure>', lambda e: self._sync_scroll())
        self.bind_all('<MouseWheel>', _on_wheel)
        self.bind('<FocusIn>', self._on_focus_in, add='+')
        for key in ('<Prior>', '<Next>', '<Up>', '<Down>'):
            self.bind(key, self._on_key_scroll)

        hdr = tk.Frame(wrap, bg=BG); hdr.pack(fill='x', pady=(0, 18))
        logo_font = (FONT_D, 15, 'bold')
        logo_tw, logo_lh = measure_text(hdr, 'NX', logo_font)
        logo_w, logo_h = box_size(logo_tw, logo_lh, min_w=46, min_h=46, pad_x=16, pad_y=16, square=True)
        logo = tk.Canvas(hdr, width=logo_w, height=logo_h, bg=BG, highlightthickness=0, takefocus=0); logo.pack(side='left')
        rounded(logo, 1, 1, logo_w - 1, logo_h - 1, min(12, logo_h // 3), fill=PINK_DEEP, outline=PINK, width=1)   # a flat monogram tile
        logo.create_text(logo_w // 2, logo_h // 2, text='NX', fill=PINK, font=logo_font)
        self._pill_font = tkfont.Font(root=hdr, font=(FONT, 9))
        self.pill = tk.Canvas(hdr, width=184, height=30, bg=BG, highlightthickness=0, cursor='hand2', takefocus=1); self.pill.pack(side='right', anchor='n', pady=(4, 0), padx=(12, 0))
        self._pill_focused, self._pill_state = False, ('Checking tools…', FAINT)
        self.pill.bind('<Button-1>', lambda e: self._open_doctor())
        self.pill.bind('<FocusIn>', lambda e: self._set_pill_focus(True))
        self.pill.bind('<FocusOut>', lambda e: self._set_pill_focus(False))
        self._pill('Checking tools…', FAINT)
        tt = tk.Frame(hdr, bg=BG); tt.pack(side='left', padx=14, fill='x', expand=True)
        tk.Label(tt, text='NXNative', bg=BG, fg=TEXT, font=(FONT_D, 20, 'bold'), anchor='w').pack(fill='x')
        hdr_sub = tk.Label(tt, text='Native iPhone & iPad builds, made on Windows', bg=BG, fg=MUTED, font=(FONT, 10), anchor='w', justify='left'); hdr_sub.pack(fill='x')
        bind_wrap(tt, hdr_sub, min_width=140)
        nav = tk.Frame(wrap, bg=BG)
        nav.pack(fill='x', pady=(0, 10))
        Link(nav, 'Library', lambda: self._browse('Library'), bg=BG, size=10).pack(side='left')
        self.queue_link = Link(nav, 'Queue', lambda: self._browse('Queue'), bg=BG, size=10)
        self.queue_link.pack(side='left', padx=16)
        Link(nav, 'History', lambda: self._browse('History'), bg=BG, size=10).pack(side='left')
        nav_right = tk.Frame(nav, bg=BG)
        nav_right.pack(side='right')
        self.update_link = Link(nav_right, 'Updates', self._updates, bg=BG, color=MUTED)
        self.update_link.pack(side='left', padx=(0, 16))
        Link(nav_right, 'Cache', self._cache, bg=BG, color=MUTED).pack(side='left', padx=(0, 16))
        self.settings_link = Link(nav_right, 'Settings', self._open_settings, bg=BG, color=MUTED)
        self.settings_link.pack(side='left')
        self.live = tk.Label(wrap, text='', bg=BG, fg=PINK_HI, font=(FONT, 10, 'bold'), anchor='w')
        self.live.pack(fill='x')
        self.lock_lbl = tk.Label(wrap, text='', bg=BG, fg=MUTED, font=(FONT, 9), anchor='w')

        # 1. game files
        self.c1 = Surface(wrap); self.c1.pack(fill='x', pady=(0, 12))
        b = self.c1.body
        top = tk.Frame(b, bg=CARD); top.pack(fill='x')
        more_slot = tk.Frame(top, bg=CARD); more_slot.pack(side='right')
        self.more = tk.Frame(more_slot, bg=CARD); self.more.pack(side='right')
        self.add_files_link = Link(self.more, 'Add files', self._add_files); self.add_files_link.pack(side='left', padx=(0, 4))
        self.add_folder_link = Link(self.more, 'Choose folder', self._add_folder); self.add_folder_link.pack(side='left')
        self._step(top, '1', 'Game files', 'Base game, plus its update and DLC if you have them')
        self.files_box = tk.Frame(b, bg=CARD); self.files_box.pack(fill='x', pady=(14, 0))
        self.drop = tk.Canvas(self.files_box, height=118, bg=CARD, highlightthickness=0, cursor='hand2', takefocus=1)
        self._drop_hover = self._drop_focused = False
        self.drop.bind('<Configure>', lambda e: self._draw_drop())
        self.drop.bind('<Button-1>', lambda e: not self._is_busy() and self._add_files())
        self.drop.bind('<Enter>', lambda e: not self._is_busy() and self._draw_drop(True))
        self.drop.bind('<Leave>', lambda e: self._draw_drop(False))
        self.drop.bind('<FocusIn>', lambda e: not self._is_busy() and self._set_drop_focus(True))
        self.drop.bind('<FocusOut>', lambda e: self._set_drop_focus(False))
        self.rows = tk.Frame(self.files_box, bg=CARD)
        actions = tk.Frame(b, bg=CARD)
        actions.pack(fill='x', pady=(10, 0))
        self.new_game_link = Link(actions, 'New game', self._new_game, color=MUTED); self.new_game_link.pack(side='left')
        actions_right = tk.Frame(actions, bg=CARD)
        actions_right.pack(side='right')
        self.add_queue_link = Link(actions_right, 'Add to queue', lambda: self._remember(True)); self.add_queue_link.pack(side='left', padx=(0, 18))
        self.save_lib_link = Link(actions_right, 'Save to library', self._remember); self.save_lib_link.pack(side='left')

        # 2. prod.keys
        self.c2 = Surface(wrap); self.c2.pack(fill='x', pady=(0, 12))
        top = tk.Frame(self.c2.body, bg=CARD); top.pack(fill='x')
        self.keys_btn = Ghost(top, 'Browse', self._pick_keys); self.keys_btn.pack(side='right')
        self._step(top, '2', 'prod.keys', 'The keys dumped from your own Switch')
        self.key_row = tk.Frame(self.c2.body, bg=CARD); self.key_row.pack(fill='x', pady=(14, 0))
        self.key_check = self.key_lbl = None

        # 3. package: one IPA, or a small app IPA plus a separate RomFS.img
        self.c3 = Surface(wrap); self.c3.pack(fill='x', pady=(0, 12))
        top = tk.Frame(self.c3.body, bg=CARD); top.pack(fill='x')
        self._step(top, '3', 'Package', 'How the game reaches your iPhone or iPad')
        tiles = tk.Frame(self.c3.body, bg=CARD); tiles.pack(fill='x', pady=(14, 0))
        tiles.columnconfigure(0, weight=1, uniform='t'); tiles.columnconfigure(1, weight=1, uniform='t')
        self.split = bool(self.s.get('split', False))
        self.tiles = [Choice(tiles, 'Single IPA', 'Everything in one file. Simplest to install.', lambda: self._set_split(False)),
                      Choice(tiles, 'App + RomFS.img', 'Small IPA that signs in seconds. Copy RomFS.img to Documents/romfs.img once.', lambda: self._set_split(True))]
        self.tiles[0].grid(row=0, column=0, sticky='nsew', padx=(0, 6)); self.tiles[1].grid(row=0, column=1, sticky='nsew', padx=(6, 0))
        # Increased Memory Limit: embedded in the ad-hoc signature; requires a signer that preserves the entitlement
        tk.Label(self.c3.body, text='Increased Memory Limit', bg=CARD, fg=TEXT, font=(FONT, 10, 'bold'), anchor='w').pack(fill='x', pady=(16, 0))
        tiles2 = tk.Frame(self.c3.body, bg=CARD); tiles2.pack(fill='x', pady=(8, 0))
        tiles2.columnconfigure(0, weight=1, uniform='t'); tiles2.columnconfigure(1, weight=1, uniform='t')
        self.iml = bool(self.s.get('iml', True))
        self.iml_tiles = [Choice(tiles2, 'On', 'More memory for large games. Requires a signer that preserves it (Impactor or AltStore Classic 2.2+; Sideloadly strips it).', lambda: self._set_iml(True)),
                          Choice(tiles2, 'Off', 'Standard memory limit. Use this for signers that refuse or strip extra memory.', lambda: self._set_iml(False))]
        self.iml_tiles[0].grid(row=0, column=0, sticky='nsew', padx=(0, 6)); self.iml_tiles[1].grid(row=0, column=1, sticky='nsew', padx=(6, 0))
        out = tk.Frame(self.c3.body, bg=CARD); out.pack(fill='x', pady=(12, 0))
        out.columnconfigure(0, weight=1)
        self.out_lbl = tk.Label(out, text='', bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w')
        bind_responsive_text(self.out_lbl, mode='middle', min_width=80, pad=6)
        self.out_lbl.grid(row=0, column=0, sticky='ew', padx=(0, 6))
        out_acts = tk.Frame(out, bg=CARD)
        out_acts.grid(row=0, column=1, sticky='e')
        self.out_link = Link(out_acts, 'Change', self._pick_out); self.out_link.pack(side='left', padx=(0, 4))
        self.out_reset = Link(out_acts, 'Reset', self._reset_out, color=MUTED)
        self._sync_out_wrap = lambda: None

        # 4. customize & features: app identity, gameplay features, and collapsible developer options
        self.c4 = Surface(wrap); self.c4.pack(fill='x', pady=(0, 16))
        top4 = tk.Frame(self.c4.body, bg=CARD); top4.pack(fill='x')
        self.adv_link = Link(top4, 'Show ▸', self._toggle_adv, color=MUTED); self.adv_link.pack(side='right')
        self._step(top4, '4', 'Customize & features', 'App identity, mods, achievements, and display options')
        self.adv = tk.Frame(self.c4.body, bg=CARD)
        self._build_advanced(self.adv)

        # pre-build compatibility banner (shown above Build IPA only when warnings apply)
        self.compat_warnings = []
        self.compat_card = Surface(wrap, pad=14, radius=14, fill=WARN_BG, outline=WARN_OUTLINE)
        self.compat_card.body.configure(bg=WARN_BG)

        # build
        self.btn = BuildButton(wrap, self._start); self.btn.pack(fill='x')
        under = tk.Frame(wrap, bg=BG); under.pack(fill='x', pady=(10, 0), padx=4)
        self.det_link = Link(under, 'Show details', self._toggle_details, bg=BG, color=MUTED); self.det_link.pack(side='right')
        self.cancel = Link(under, 'Cancel', self._cancel, bg=BG, color=BAD)
        self.stop_queue_btn = Link(under, 'Stop queue', lambda: self._cancel(stop_queue=True), bg=BG, color=BAD)
        self.tools_link = Link(under, 'Check tools', self._open_doctor, bg=BG, color=PINK)
        self.status = tk.Label(under, text='', bg=BG, fg=MUTED, font=(FONT, 9), anchor='w'); self.status.pack(side='left', fill='x', expand=True)

        # result
        self.result = Surface(wrap, fill=RES_BG, outline=RES_OUTLINE)
        rb = self.result.body; rb.configure(bg=RES_BG)
        tk.Label(rb, text='✓', bg=RES_BG, fg=OK, font=(FONT_D, 18, 'bold')).pack(side='left', anchor='n', padx=(0, 12))
        rbtns = tk.Frame(rb, bg=RES_BG); rbtns.pack(side='right', anchor='n', padx=(10, 0))
        self.res_open_btn = Ghost(rbtns, 'Show in folder', self._open_out, bg=RES_BG); self.res_open_btn.pack(anchor='e')
        self.res_btn = self.res_open_btn
        self.res_romfs_btn = Ghost(rbtns, 'Open RomFS folder', self._open_romfs, bg=RES_BG)
        rt = tk.Frame(rb, bg=RES_BG); rt.pack(side='left', fill='x', expand=True)
        tk.Label(rt, text='Your IPA is ready', bg=RES_BG, fg=TEXT, font=(FONT, 11, 'bold'), anchor='w').pack(fill='x')
        self.res_path = tk.Label(rt, text='', bg=RES_BG, fg=MUTED, font=(FONT, 9), anchor='w'); self.res_path.pack(fill='x')
        self.res_hint = tk.Label(rt, text='', bg=RES_BG, fg=FAINT, font=(FONT, 9), anchor='w', justify='left'); self.res_hint.pack(fill='x', pady=(4, 0))
        self.res_mods = tk.Label(rt, text='', bg=RES_BG, fg=WARN, font=(FONT, 9), anchor='w', justify='left', wraplength=480)
        bind_responsive_text(self.res_path, mode='middle', min_width=120, pad=6)
        bind_responsive_text(self.res_hint, mode='wrap', min_width=120, pad=6, container=rt)
        bind_responsive_text(self.res_mods, mode='wrap', min_width=120, pad=6, container=rt)

        # capture IPA result (runtime-compiled shaders)
        self.cap_card = Surface(wrap, fill=CAP_BG, outline=PINK)
        cb = self.cap_card.body; cb.configure(bg=CAP_BG)
        tk.Label(cb, text='◈', bg=CAP_BG, fg=PINK, font=(FONT_D, 18, 'bold')).pack(side='left', padx=(0, 12))
        self.cap_btn = Ghost(cb, 'Show capture IPA in folder', self._open_capture, bg=CAP_BG); self.cap_btn.pack(side='right', padx=(10, 0))
        ct = tk.Frame(cb, bg=CAP_BG); ct.pack(side='left', fill='x', expand=True)
        tk.Label(ct, text='Capture IPA ready — shader capture needed', bg=CAP_BG, fg=TEXT, font=(FONT, 11, 'bold'), anchor='w').pack(fill='x')
        self.cap_path = tk.Label(ct, text='', bg=CAP_BG, fg=MUTED, font=(FONT, 9), anchor='w'); self.cap_path.pack(fill='x')
        self.cap_hint = tk.Label(ct, text='', bg=CAP_BG, fg=FAINT, font=(FONT, 9), anchor='w', justify='left'); self.cap_hint.pack(fill='x')
        bind_responsive_text(self.cap_path, mode='middle', min_width=120, pad=6)
        bind_responsive_text(self.cap_hint, mode='wrap', min_width=120, pad=6, container=ct)

        # inline failure diagnostics & recovery card
        self.err_card = Surface(wrap, fill=ERR_BG, outline=ERR_OUTLINE)
        eb = self.err_card.body; eb.configure(bg=ERR_BG)
        etop = tk.Frame(eb, bg=ERR_BG); etop.pack(fill='x')
        tk.Label(etop, text='✕', bg=ERR_BG, fg=BAD, font=(FONT_D, 16, 'bold')).pack(side='left', anchor='n', padx=(0, 12))
        et = tk.Frame(etop, bg=ERR_BG); et.pack(side='left', fill='x', expand=True)
        self.err_title = tk.Label(et, text='Build failed', bg=ERR_BG, fg=TEXT, font=(FONT, 11, 'bold'), anchor='w')
        self.err_title.pack(fill='x')
        self.err_msg = tk.Label(et, text='', bg=ERR_BG, fg=BAD, font=(FONT, 9), anchor='w', justify='left', wraplength=600)
        self.err_msg.pack(fill='x', pady=(4, 0))
        self.err_logs = tk.Label(et, text='', bg=ERR_BG, fg=MUTED, font=(FONT, 9), anchor='w', justify='left', wraplength=600)
        self.err_logs.pack(fill='x', pady=(4, 0))
        self.err_hint = tk.Label(et, text='', bg=ERR_BG, fg=FAINT, font=(FONT, 9), anchor='w', justify='left', wraplength=600)
        et.bind('<Configure>', lambda e: (
            self.err_msg.configure(wraplength=max(200, e.width)),
            self.err_logs.configure(wraplength=max(200, e.width)),
            self.err_hint.configure(wraplength=max(200, e.width)),
        ))
        self.err_actions = tk.Frame(eb, bg=ERR_BG); self.err_actions.pack(fill='x', pady=(12, 0))
        self.err_open_logs = Ghost(self.err_actions, 'Open logs', self._open_error_logs, bg=ERR_BG)
        self.err_open_logs.pack(side='left', padx=(0, 8))
        self.err_retry = Ghost(self.err_actions, 'Retry build', self._retry_build, bg=ERR_BG)
        self.err_retry.pack(side='left', padx=(0, 8))
        self.err_check_tools = Ghost(self.err_actions, 'Check tools', self._open_doctor, bg=ERR_BG)
        self.err_check_tools.pack(side='left', padx=(0, 8))
        self.err_copy = Ghost(self.err_actions, 'Copy error', self._copy_error, bg=ERR_BG)
        self.err_copy.pack(side='left')

        # details (the log)
        self.det = tk.Frame(wrap, bg=BG)
        self.log = tk.Text(self.det, height=12, wrap='word', font=(MONO, 9), state='disabled', relief='flat', bg=LOG_BG, fg='#cfccd8',
                           insertbackground=PINK, selectbackground=PINK_LO, padx=12, pady=10, bd=0, takefocus=1, **focus_style(BORDER))
        sb = ttk.Scrollbar(self.det, command=self.log.yview, style='Dark.Vertical.TScrollbar'); self.log.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y'); self.log.pack(fill='both', expand=True)
        for tag, col in (('red', BAD), ('ok', OK), ('dim', FAINT), ('pink', PINK_HI)): self.log.tag_configure(tag, foreground=col)

    def _intro(self):   # what a build uses when nothing is changed: the pipeline's own defaults
        self._write('NXNative for Windows\n', 'pink')
        for k, v in (('App name', "the game's own name"), ('Bundle ID', 'org.nxnativewindows.<title ID>'), ('Language', "the game's default (en-US when it has it)"),
                     ('IPA', 'saved next to your game files'), ('Package', 'one IPA, or App + RomFS.img (step 03)'), ('Memory', 'Increased Memory Limit requested (step 03)'), ('Signing', 'ad-hoc; Impactor or AltStore Classic 2.2+ preserves extra memory')):
            self._write(f'  {k:<10}', 'dim'); self._write(f'{v}\n')
        self._write('\nPick the game files and prod.keys above, then press Build IPA.\n', 'dim')

    def _step(self, parent, n, title, sub):
        tk.Label(parent, text=f'{int(n):02d}', bg=CARD, fg=PINK, font=(MONO, 10, 'bold')).pack(side='left', anchor='n', pady=(2, 0))
        t = tk.Frame(parent, bg=CARD); t.pack(side='left', padx=(10, 12), fill='x', expand=True)
        tk.Label(t, text=title, bg=CARD, fg=TEXT, font=(FONT, 11, 'bold'), anchor='w').pack(fill='x')
        sub_lbl = tk.Label(t, text=sub, bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w', justify='left'); sub_lbl.pack(fill='x')
        bind_wrap(t, sub_lbl, min_width=160)

    def _set_pill_focus(self, focused):
        self._pill_focused = focused
        self._pill(*self._pill_state)

    def _pill(self, text, color):
        self._pill_state = (text, color)
        c = self.pill
        f = self._pill_font
        cur_scale = str(c.tk.call('tk', 'scaling'))
        if getattr(self, '_pill_font_scale', None) != cur_scale:
            f.configure(size=f.cget('size'))
            self._pill_font_scale = cur_scale
        tw = f.measure(text)
        lh = f.metrics('linespace')
        w_base, h_base, dot_d, text_x = pill_size(tw, lh)
        dot = max(dot_d, int(round(lh * 0.5)))
        pad_l = max(14, int(round(lh * 0.85)))
        gap = max(8, int(round(lh * 0.5)))
        pad_r = max(16, int(round(lh * 0.95)))
        w = max(w_base, pad_l + dot + gap + tw + pad_r)
        h = max(h_base, lh + max(12, int(round(lh * 0.75))))
        if int(float(c['width'])) != w or int(float(c['height'])) != h:
            c.configure(width=w, height=h)
        c.delete('all')
        if self._pill_focused:
            rounded(c, 2, 2, w - 2, h - 2, (h - 4) // 2, fill=CARD, outline=FOCUS_COLOR, width=FOCUS_THICKNESS)
        else:
            rounded(c, 1, 1, w - 1, h - 1, (h - 2) // 2, fill=CARD, outline=BORDER)
        cy = h / 2
        c.create_oval(pad_l, cy - dot / 2, pad_l + dot, cy + dot / 2, fill=color, outline='')
        c.create_text(max(text_x, pad_l + dot + gap), cy, text=text, anchor='w', fill=TEXT if color != FAINT else MUTED, font=f)

    def _set_drop_focus(self, focused):
        self._drop_focused = focused
        self._draw_drop()

    def _draw_drop(self, hover=None):
        if hover is not None: self._drop_hover = hover
        busy = self._is_busy()
        hover = False if busy else self._drop_hover
        focused = False if busy else self._drop_focused
        c = self.drop; c.delete('all'); w = c.winfo_width()
        if w < 10: return
        plus_font = (FONT_D, 18, 'bold')
        title_font = (FONT, 10, 'bold')
        sub_font = (FONT, 9)
        title_txt = 'Drop or click to choose your NSP / XCI / NUP files'
        sub_txt = 'Locked while the active task is running' if busy else 'NSZ, XCZ, Switch 2 NUP, prod.keys, or folders work too'
        _, plus_h = measure_text(c, '+', plus_font)
        title_w, title_h = measure_text(c, title_txt, title_font)
        sub_w, sub_h = measure_text(c, sub_txt, sub_font)
        m = drop_metrics(w, plus_h, title_w, title_h, sub_w, sub_h)
        t1 = c.create_text(w // 2, m['title_y'], text=title_txt, fill=DISABLED_FG if busy else TEXT, font=title_font,
                           anchor='n', justify='center', width=m['wrap'])
        b1 = c.bbox(t1)
        sub_y = (b1[3] + m['gap2']) if b1 else m['sub_y']
        t2 = c.create_text(w // 2, sub_y, text=sub_txt, fill=DISABLED_FG if busy else FAINT, font=sub_font,
                           anchor='n', justify='center', width=m['wrap'])
        b2 = c.bbox(t2)
        req_h = max(m['height'], (b2[3] + m['bottom_pad']) if b2 else m['height'])
        if int(float(c['height'])) != req_h:
            c.configure(height=req_h)
        h = max(req_h, c.winfo_height())
        if busy:
            border = rounded(c, 1, 1, w - 1, h - 1, 14, fill=DISABLED_BG, outline=DISABLED_OUTLINE, dash=(6, 4), width=1)
            c.tag_lower(border)
            r = m['circle_d'] // 2
            c.create_oval(w // 2 - r, m['circle_y1'], w // 2 + r, m['circle_y1'] + m['circle_d'], fill=FIELD, outline='')
            c.create_text(w // 2, m['plus_y'], text='+', fill=DISABLED_FG, font=plus_font)
            return
        if focused:
            border = rounded(c, 2, 2, w - 2, h - 2, 14, fill=FIELD if hover else DROP_BG, outline=FOCUS_COLOR, width=FOCUS_THICKNESS)
        else:
            border = rounded(c, 1, 1, w - 1, h - 1, 14, fill=FIELD if hover else DROP_BG, outline=PINK if hover else DROP_OUTLINE, dash=(6, 4), width=1)
        c.tag_lower(border)
        r = m['circle_d'] // 2
        c.create_oval(w // 2 - r, m['circle_y1'], w // 2 + r, m['circle_y1'] + m['circle_d'], fill=PINK_DEEP, outline='')
        c.create_text(w // 2, m['plus_y'], text='+', fill=PINK, font=plus_font)

    def _entry(self, parent, var, placeholder=''):
        e = tk.Entry(parent, textvariable=var, bg=FIELD, fg=TEXT, disabledbackground=DISABLED_BG,
                     disabledforeground=DISABLED_FG, insertbackground=PINK, relief='flat',
                     font=(FONT, 9), **focus_style(BORDER))
        return e

    def _build_advanced(self, parent):
        tk.Frame(parent, bg=BORDER, height=1).pack(fill='x', pady=(12, 10))
        self._adv_entries, self._adv_combos, self._adv_checks, self._adv_links = [], [], [], []

        # App identity subsection
        tk.Label(parent, text='App identity', bg=CARD, fg=TEXT, font=(FONT, 10, 'bold'), anchor='w').pack(fill='x', pady=(0, 6))
        id_grid = tk.Frame(parent, bg=CARD); id_grid.pack(fill='x')
        id_grid.columnconfigure(1, weight=1); id_grid.columnconfigure(3, weight=1)

        def id_lbl(r, c, text):
            tk.Label(id_grid, text=text, bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w').grid(row=r, column=c, sticky='w', padx=(0 if c == 0 else 14, 8), pady=5)

        id_lbl(0, 0, 'App name')
        e = self._entry(id_grid, self.app_name_var); e.grid(row=0, column=1, sticky='ew', pady=5, ipady=4)
        self._adv_entries.append(e)
        id_lbl(0, 2, 'Language')
        cb = ttk.Combobox(id_grid, textvariable=self.lang_var, values=LANGUAGES, state='readonly', style='Dark.TCombobox', width=12)
        cb.grid(row=0, column=3, sticky='ew', pady=5); self._adv_combos.append(cb)

        id_lbl(1, 0, 'Custom icon')
        icon_f = tk.Frame(id_grid, bg=CARD); icon_f.grid(row=1, column=1, columnspan=3, sticky='ew', pady=5)
        e = self._entry(icon_f, self.icon_var); e.pack(side='left', fill='x', expand=True, ipady=4)
        self._adv_entries.append(e)
        l = Link(icon_f, 'Browse', self._pick_icon); l.pack(side='left', padx=(8, 4)); self._adv_links.append(l)
        l = Link(icon_f, 'Clear', self._clear_icon, color=MUTED); l.pack(side='left'); self._adv_links.append(l)

        # Gameplay subsection
        tk.Label(parent, text='Gameplay', bg=CARD, fg=TEXT, font=(FONT, 10, 'bold'), anchor='w').pack(fill='x', pady=(12, 6))
        mods_row = tk.Frame(parent, bg=CARD); mods_row.pack(fill='x', pady=(0, 4))
        tk.Label(mods_row, text='Mods folder', bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w').pack(side='left', padx=(0, 8))
        e = self._entry(mods_row, self.mods_var); e.pack(side='left', fill='x', expand=True, ipady=4)
        self._adv_entries.append(e)
        l = Link(mods_row, 'Browse', self._pick_mods); l.pack(side='left', padx=(8, 4)); self._adv_links.append(l)
        l = Link(mods_row, 'Auto', self._reset_mods_dir, color=MUTED); l.pack(side='left', padx=(0, 4)); self._adv_links.append(l)
        l = Link(mods_row, 'Manage mods', self._manage_mods); l.pack(side='left', padx=(4, 0)); self._adv_links.append(l)

        self.mods_lbl = tk.Label(parent, text='', bg=CARD, fg=FAINT, font=(FONT, 9), anchor='w', justify='left')
        self.mods_lbl.pack(fill='x', pady=(2, 6))
        bind_responsive_text(self.mods_lbl, mode='wrap', min_width=160, pad=4, container=parent)
        self.mods_var.trace_add('write', lambda *_args: self._update_mods_summary())
        features = tk.Frame(parent, bg=CARD); features.pack(fill='x', pady=4)
        for label, var in (('Apply mods', self.mods_enabled_var), ('Enable achievements', self.achievements_var)):
            ck = tk.Checkbutton(features, text=label, variable=var, bg=CARD, fg=TEXT, disabledforeground=DISABLED_FG, selectcolor=FIELD,
                                activebackground=CARD, activeforeground=TEXT, font=(FONT, 9), **focus_style(CARD),
                                command=self._update_mods_summary)
            ck.pack(side='left', padx=(0, 18)); self._adv_checks.append(ck)
        self.catalog_link = Link(features, 'View catalog', self._catalog)
        self.catalog_link.pack(side='right')

        shader_row = tk.Frame(parent, bg=CARD); shader_row.pack(fill='x', pady=(4, 2))
        ck = tk.Checkbutton(shader_row, text='Split shaders (--shader-files)', variable=self.shader_files_var, bg=CARD, fg=TEXT, disabledforeground=DISABLED_FG,
                            selectcolor=FIELD, activebackground=CARD, activeforeground=TEXT, font=(FONT, 9), bd=0,
                            **focus_style(CARD))
        ck.pack(side='left', padx=(0, 10)); self._adv_checks.append(ck)
        tk.Label(shader_row, text='AltStore 2 GiB limit: also choose App + RomFS.img',
                 bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w').pack(side='left', fill='x', expand=True)

        external_row = tk.Frame(parent, bg=CARD); external_row.pack(fill='x', pady=(2, 2))
        ck = tk.Checkbutton(external_row, text='External NVN shaders (separate from IPA)', variable=self.msl_external_var, bg=CARD, fg=TEXT, disabledforeground=DISABLED_FG,
                            selectcolor=FIELD, activebackground=CARD, activeforeground=TEXT, font=(FONT, 9), bd=0, **focus_style(CARD))
        ck.pack(side='left', padx=(0, 10)); self._adv_checks.append(ck)
        tk.Label(external_row, text='Creates .ipa.external; copy its msl folder to Documents',
                 bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w').pack(side='left', fill='x', expand=True)

        checks = tk.Frame(parent, bg=CARD); checks.pack(fill='x', pady=(2, 0))
        ck = tk.Checkbutton(checks, text='Show FPS counter in game', variable=self.show_fps_var, bg=CARD, fg=TEXT, disabledforeground=DISABLED_FG,
                            selectcolor=FIELD, activebackground=CARD, activeforeground=TEXT, font=(FONT, 9), bd=0, **focus_style(CARD))
        ck.pack(side='left'); self._adv_checks.append(ck)

        # Nested collapsible developer options
        tk.Frame(parent, bg=BORDER, height=1).pack(fill='x', pady=(12, 8))
        dev_hdr = tk.Frame(parent, bg=CARD); dev_hdr.pack(fill='x')
        self.dev_link = Link(dev_hdr, 'Developer options ▸', self._toggle_dev, color=MUTED)
        self.dev_link.pack(side='left')

        self.dev = tk.Frame(parent, bg=CARD)
        dev_grid = tk.Frame(self.dev, bg=CARD); dev_grid.pack(fill='x', pady=(6, 0))
        dev_grid.columnconfigure(1, weight=1)

        tk.Label(dev_grid, text='Bundle ID', bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w').grid(row=0, column=0, sticky='w', padx=(0, 12), pady=5)
        e = self._entry(dev_grid, self.bundle_id_var); e.grid(row=0, column=1, sticky='ew', pady=5, ipady=4)
        self._adv_entries.append(e)

        tk.Label(dev_grid, text='Minimum iOS shader target', bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w').grid(row=1, column=0, sticky='w', padx=(0, 12), pady=5)
        cb = ttk.Combobox(dev_grid, textvariable=self.pso_min_var, values=PSO_TARGETS, state='readonly', style='Dark.TCombobox', width=12)
        cb.grid(row=1, column=1, sticky='w', pady=5); self._adv_combos.append(cb)

        dev_grid.columnconfigure(3, weight=1)
        tk.Label(dev_grid, text='Version (-p)', bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w').grid(row=2, column=0, sticky='w', padx=(0, 12), pady=5)
        e = self._entry(dev_grid, self.package_var); e.grid(row=2, column=1, sticky='ew', pady=5, ipady=4); self._adv_entries.append(e)
        tk.Label(dev_grid, text='Program index', bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w').grid(row=2, column=2, sticky='w', padx=(14, 8), pady=5)
        e = self._entry(dev_grid, self.program_var); e.grid(row=2, column=3, sticky='ew', pady=5, ipady=4); self._adv_entries.append(e)

        tk.Label(dev_grid, text='Builds folder', bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w').grid(row=3, column=0, sticky='w', padx=(0, 12), pady=5)
        br_f = tk.Frame(dev_grid, bg=CARD); br_f.grid(row=3, column=1, columnspan=3, sticky='ew', pady=5)
        e = self._entry(br_f, self.build_root_var); e.pack(side='left', fill='x', expand=True, ipady=4); self._adv_entries.append(e)
        l = Link(br_f, 'Browse', self._pick_build_root); l.pack(side='left', padx=(8, 4)); self._adv_links.append(l)
        l = Link(br_f, 'Clear', lambda: not self._is_busy() and self.build_root_var.set(''), color=MUTED); l.pack(side='left'); self._adv_links.append(l)

        tk.Label(dev_grid, text='Work dir', bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w').grid(row=4, column=0, sticky='w', padx=(0, 12), pady=5)
        wd_f = tk.Frame(dev_grid, bg=CARD); wd_f.grid(row=4, column=1, columnspan=3, sticky='ew', pady=5)
        e = self._entry(wd_f, self.work_dir_var); e.pack(side='left', fill='x', expand=True, ipady=4); self._adv_entries.append(e)
        l = Link(wd_f, 'Browse', self._pick_work_dir); l.pack(side='left', padx=(8, 4)); self._adv_links.append(l)
        l = Link(wd_f, 'Clear', lambda: not self._is_busy() and self.work_dir_var.set(''), color=MUTED); l.pack(side='left'); self._adv_links.append(l)

        tk.Label(dev_grid, text='DLC folder', bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w').grid(row=5, column=0, sticky='w', padx=(0, 12), pady=5)
        aoc_f = tk.Frame(dev_grid, bg=CARD); aoc_f.grid(row=5, column=1, columnspan=3, sticky='ew', pady=5)
        e = self._entry(aoc_f, self.aoc_dir_var); e.pack(side='left', fill='x', expand=True, ipady=4); self._adv_entries.append(e)
        l = Link(aoc_f, 'Browse', self._pick_aoc_dir); l.pack(side='left', padx=(8, 4)); self._adv_links.append(l)
        l = Link(aoc_f, 'Clear', lambda: not self._is_busy() and self.aoc_dir_var.set(''), color=MUTED); l.pack(side='left'); self._adv_links.append(l)

        shader_hint = tk.Label(self.dev, text='Keep Auto unless you need to target a specific iOS version for precompiled shaders.',
                               bg=CARD, fg=FAINT, font=(FONT, 9), anchor='w', justify='left')
        shader_hint.pack(fill='x', pady=(0, 8))
        self.dev.bind('<Configure>', lambda e, s=shader_hint: s.configure(wraplength=max(160, e.width)))

        cache_row = tk.Frame(self.dev, bg=CARD); cache_row.pack(fill='x', pady=(2, 0))
        ck = tk.Checkbutton(cache_row, text='Rebuild compiler cache once', variable=self.clean_obj_var, bg=CARD, fg=MUTED, disabledforeground=DISABLED_FG,
                            selectcolor=FIELD, activebackground=CARD, activeforeground=TEXT, font=(FONT, 9), bd=0, **focus_style(CARD))
        ck.pack(side='left'); self._adv_checks.append(ck)
        Link(cache_row, 'Manage compile cache', self._cache).pack(side='right')

        cleanup = tk.Frame(parent, bg=CARD); cleanup.pack(fill='x', pady=(6, 0))
        self.delete_extracted_chk = tk.Checkbutton(
            cleanup, text='Delete extracted files after build', variable=self.delete_extracted_var,
            bg=CARD, fg=TEXT, disabledforeground=FAINT, selectcolor=FIELD,
            activebackground=CARD, activeforeground=TEXT, font=(FONT, 9), bd=0, **focus_style(CARD),
        )
        self.delete_extracted_chk.pack(anchor='w')
        self.delete_extracted_hint = tk.Label(cleanup, text='', bg=CARD, fg=FAINT, font=(FONT, 8), anchor='w')
        self.delete_extracted_hint.pack(fill='x', padx=(22, 0))

    def _toggle_adv(self):
        self.adv_open = not self.adv_open
        if self.adv_open:
            self.adv.pack(fill='x')
            self.adv_link.base = PINK
            self.adv_link.configure(text='Hide ▾', fg=PINK_HI if self.adv_link._focused else PINK)
            self._update_mods_summary()
        else:
            self.adv.pack_forget()
            self.adv_link.base = MUTED
            self.adv_link.configure(text='Show ▸', fg=PINK_HI if self.adv_link._focused else MUTED)
        self.after_idle(self._fit_all)

    def _toggle_dev(self):
        self.dev_open = not self.dev_open
        if self.dev_open:
            self.dev.pack(fill='x')
            self.dev_link.base = PINK
            self.dev_link.configure(text='Developer options ▾', fg=PINK_HI if self.dev_link._focused else PINK)
        else:
            self.dev.pack_forget()
            self.dev_link.base = MUTED
            self.dev_link.configure(text='Developer options ▸', fg=PINK_HI if self.dev_link._focused else MUTED)
        self.after_idle(self._fit_all)

    def _active_mods_dir(self):
        explicit = self.mods_var.get().strip()
        if explicit:
            p = Path(explicit)
            return p if p.is_dir() else None
        if not self.files: return None
        first = Path(self.files[0])
        cands = [first / 'mods', first.parent / 'mods'] if first.is_dir() else [first.parent / 'mods']
        return next((c for c in cands if c.is_dir()), None)

    def _active_game_build_info(self):
        if not self.files:
            return '', ''
        game = self.library.games.get(library.key(self.files))
        if game and game.get('build'):
            return game['build'], game.get('version', '')
        tid = (game.get('title_id') if game else None) or title_id(self.files) or ''
        ver = game.get('version', '') if game else ''
        if tid:
            cand = Path(self.files[0]).parent / f'{tid}_build'
            if cand.is_dir():
                return str(cand), ver
        return '', ver

    def _reset_mods_dir(self):
        if self.mods_var.get().strip():
            self.mods_var.set('')
            self.mods_selected = None
            self.mods_order = None
        self._update_mods_summary()

    def _update_mods_summary(self):
        if not hasattr(self, 'mods_lbl'): return
        enabled = bool(self.mods_enabled_var.get())
        explicit = self.mods_var.get().strip()
        md = self._active_mods_dir()
        info = None
        discovered = None
        if enabled and md:
            try:
                import mods as mods_mod
                info = mods_mod.inspect(md)
                if not info.get('issues'):
                    discovered = mods_mod.discover(md)
            except Exception:
                info = None
        if enabled and md and discovered:
            total = len(discovered)
            if self.mods_selected is None:
                enabled_entries = discovered
            else:
                sel_cf = {s.casefold() for s in self.mods_selected}
                enabled_entries = [m for m in discovered if m['id'] in self.mods_selected or m['id'].casefold() in sel_cf]
            enabled_count = len(enabled_entries)
            p_cnt = sum(m['patch_count'] for m in enabled_entries)
            r_cnt = sum(len(m['romfs']) for m in enabled_entries)
            noun = 'mod' if total == 1 else 'mods'
            text = f'{enabled_count} of {total} {noun} enabled ({p_cnt} code patch(es), {r_cnt} RomFS folder(s)) in {md.name}'
            if p_cnt:
                text += ' — code patch build IDs verified during build'
                color = MUTED
            else:
                color = OK if enabled_count else MUTED
            self.mods_lbl.configure(text=text, fg=color)
        else:
            text, color = format_prebuild_mods_status(enabled, explicit, md, info)
            self.mods_lbl.configure(text=text, fg=color)
        if self.adv_open:
            self.after_idle(self._fit_all)

    def _is_busy(self):
        return bool(self.proc or self.staging or self.maintenance or self.running_queue or self.cleaning or self.updating)

    def _sync_controls(self, keep_done=False):
        busy = self._is_busy()
        enabled = not busy
        if busy:
            self.lock_lbl.configure(text='Task running — builder controls are locked until it finishes.')
            if not self.lock_lbl.winfo_manager():
                self.lock_lbl.pack(fill='x', after=self.live, pady=(2, 8))
                self.after_idle(self._fit_all)
        else:
            self.lock_lbl.configure(text='')
            if self.lock_lbl.winfo_manager():
                self.lock_lbl.pack_forget()
                self.after_idle(self._fit_all)

        for w in (self.add_files_link, self.add_folder_link, self.new_game_link,
                  self.save_lib_link, self.add_queue_link, self.keys_btn,
                  self.out_link, self.out_reset, *self.tiles, *self.iml_tiles, *self._adv_links):
            w.set_enabled(enabled)

        self.catalog_link.set_enabled(bool(self.files))

        for e in self._adv_entries:
            e.configure(state='normal' if enabled else 'disabled', cursor='xterm' if enabled else 'arrow')
        for cb in self._adv_combos:
            cb.configure(state='readonly' if enabled else 'disabled', cursor='hand2' if enabled else 'arrow')
        for ck in self._adv_checks:
            ck.configure(state='normal' if enabled else 'disabled', cursor='hand2' if enabled else 'arrow')

        if busy:
            self._drop_hover = False
            self._drop_focused = False
        self.drop.configure(cursor='hand2' if enabled else 'arrow', takefocus=1 if enabled else 0)
        self._draw_drop()

        for x in self._remove_btns:
            if x.winfo_exists():
                x.configure(fg=FAINT if enabled else DISABLED_FG,
                            cursor='hand2' if enabled else 'arrow',
                            takefocus=1 if enabled else 0)

        if not self.proc and not self.staging:
            if self.maintenance:
                self.tools_link.pack_forget()
                if self.btn.state not in ('indeterminate', 'running'):
                    self.btn.set('indeterminate', 'Setting up tools…', 0.0)
            elif self.running_queue:
                self.tools_link.pack_forget()
                self.btn.set('disabled', 'Queue running…')
            else:
                missing = self._missing_required_tools()
                if missing:
                    n = len(missing)
                    self.btn.set('blocked', f'Fix {n} missing tool{"s" if n != 1 else ""} to build')
                    if not self.tools_link.winfo_manager():
                        self.tools_link.pack(side='right', padx=(0, 10))
                else:
                    self.tools_link.pack_forget()
                    if not (keep_done and self.btn.state == 'done'):
                        needs_keys = library.requires_keys(self.files)
                        if self.files and (self.keys or not needs_keys): self.btn.set('ready', 'Build IPA')
                        else: self.btn.set('disabled', 'Add game files and prod.keys to start')
        else:
            self.tools_link.pack_forget()

        if self.browser and self.browser.winfo_exists() and hasattr(self.browser, 'sync_state'):
            self.browser.sync_state()
        if self._doctor_win and self._doctor_win.winfo_exists():
            if self._doctor_install_btn and self._doctor_install_btn.winfo_exists():
                self._doctor_install_btn.set_enabled(enabled)
            if self._doctor_xip_btn and self._doctor_xip_btn.winfo_exists():
                self._doctor_xip_btn.set_enabled(enabled)
        if self._cache_win and self._cache_win.winfo_exists() and hasattr(self._cache_win, 'sync_state'):
            self._cache_win.sync_state()

    def _clear_icon(self):
        if self._is_busy(): return
        self.icon_var.set('')

    def _auto_mods(self):
        if self._is_busy(): return
        self.mods_var.set('')
        self._update_mods_summary()

    def _pick_build_root(self):
        if self._is_busy(): return
        d = filedialog.askdirectory(title='Choose Builds Folder', initialdir=self.build_root_var.get().strip() or self._initial())
        if d: self.build_root_var.set(str(Path(d)))

    def _pick_work_dir(self):
        if self._is_busy(): return
        d = filedialog.askdirectory(title='Choose Work Dir override', initialdir=self.work_dir_var.get().strip() or self._initial())
        if d: self.work_dir_var.set(str(Path(d)))

    def _pick_aoc_dir(self):
        if self._is_busy(): return
        d = filedialog.askdirectory(title='Choose Switch 2 DLC folder (--aoc-dir)', initialdir=self.aoc_dir_var.get().strip() or self._initial())
        if d: self.aoc_dir_var.set(str(Path(d)))

    def _pick_icon(self):
        if self._is_busy(): return
        f = filedialog.askopenfilename(title='Choose app icon', initialdir=self._initial(), filetypes=[('Images', '*.png *.jpg *.jpeg'), ('All files', '*.*')])
        if f: self.icon_var.set(str(Path(f)))

    def _pick_mods(self):
        if self._is_busy(): return
        d = filedialog.askdirectory(title='Choose mods folder', initialdir=self._initial())
        if d:
            new_dir = str(Path(d))
            if new_dir != self.mods_var.get().strip():
                self.mods_selected = None
                self.mods_order = None
            self.mods_var.set(new_dir)
            self._update_mods_summary()

    def _manage_mods(self):
        if self.proc or self.staging: return
        import mods as mods_mod
        md = self._active_mods_dir()
        build_dir, version = self._active_game_build_info()
        game_name = ''
        if self.files:
            g = self.library.games.get(library.key(self.files))
            game_name = (g.get('name') if g else None) or library.identify(self.files).get('name', '')

        win = self._dialog(f'{game_name} · Mod Manager' if game_name else 'Mod Manager', '840x510', minsize=(700, 400))

        hdr = tk.Frame(win, bg=BG); hdr.pack(fill='x', padx=20, pady=(18, 10))
        tk.Label(hdr, text='Mod Manager', bg=BG, fg=TEXT, font=(FONT_D, 16, 'bold')).pack(anchor='w')
        sub_txt = f'{md}  ·  Mods apply top to bottom — later mods win RomFS conflicts.' if md else 'No mods folder detected yet. Choose a mods folder or place a mods/ folder beside your game files.'
        tk.Label(hdr, text=sub_txt, bg=BG, fg=MUTED, font=(FONT, 9), anchor='w', justify='left', wraplength=780).pack(fill='x', pady=(4, 0))

        discovered = mods_mod.discover(md, build_dir=build_dir, version=version) if md else []
        ordered = mods_mod.order_discovered(discovered, self.mods_order)

        if not ordered:
            empty = tk.Frame(win, bg=CARD, padx=20, pady=24); empty.pack(fill='both', expand=True, padx=20, pady=(4, 12))
            msg = f'No .ips, .pchtxt, or romfs mods were found in {md}.' if md else 'No mods folder is configured for this game.'
            tk.Label(empty, text=msg, bg=CARD, fg=MUTED, font=(FONT, 10), anchor='w', justify='left', wraplength=680).pack(anchor='w')
            tk.Label(empty, text='Expected layout: mods/<ModName>/exefs/*.ips|*.pchtxt, mods/<ModName>/romfs/..., or mods/atmosphere/contents/<TitleID>/...',
                     bg=CARD, fg=FAINT, font=(FONT, 9), anchor='w', justify='left', wraplength=680).pack(anchor='w', pady=(8, 0))
            foot = tk.Frame(win, bg=BG); foot.pack(fill='x', padx=20, pady=(0, 16))
            def browse_and_reopen():
                self._pick_mods()
                if win.winfo_exists(): win.destroy()
                if self._active_mods_dir(): self._manage_mods()
            Ghost(foot, 'Browse mods folder', browse_and_reopen, bg=BG).pack(side='left')
            Ghost(foot, 'Close', win.destroy, bg=BG).pack(side='right')
            win.bind('<Escape>', lambda e: win.destroy())
            win._rows = []
            return win

        sel_cf = {s.casefold() for s in self.mods_selected} if self.mods_selected is not None else None
        items = []
        for entry in ordered:
            checked = True if sel_cf is None else (entry['id'] in self.mods_selected or entry['id'].casefold() in sel_cf)
            items.append(dict(entry, var=tk.BooleanVar(win, value=checked)))

        # Column headers (shared minsizes with rows so headers align cleanly over badges)
        COL_MINSIZES = (0, 124, 78, 114, 74)
        col_hdr = tk.Frame(win, bg=FIELD, padx=12, pady=6); col_hdr.pack(fill='x', padx=20)
        col_hdr.columnconfigure(0, weight=1)
        for ci, ms in enumerate(COL_MINSIZES[1:], start=1):
            col_hdr.columnconfigure(ci, minsize=ms)
        col_hdr.columnconfigure(5, minsize=16)  # scrollbar offset
        tk.Label(col_hdr, text='Mod', bg=FIELD, fg=MUTED, font=(FONT, 9, 'bold'), anchor='w').grid(row=0, column=0, sticky='w', padx=(24, 8))
        tk.Label(col_hdr, text='Type', bg=FIELD, fg=MUTED, font=(FONT, 9, 'bold'), anchor='center').grid(row=0, column=1, sticky='ew', padx=4)
        tk.Label(col_hdr, text='Patches', bg=FIELD, fg=MUTED, font=(FONT, 9, 'bold'), anchor='w').grid(row=0, column=2, sticky='ew', padx=6)
        tk.Label(col_hdr, text='Build ID', bg=FIELD, fg=MUTED, font=(FONT, 9, 'bold'), anchor='center').grid(row=0, column=3, sticky='ew', padx=4)
        tk.Label(col_hdr, text='Order', bg=FIELD, fg=MUTED, font=(FONT, 9, 'bold'), anchor='center').grid(row=0, column=4, sticky='ew', padx=(4, 0))

        # Scrollable list area
        list_wrap = tk.Frame(win, bg=CARD); list_wrap.pack(fill='both', expand=True, padx=20, pady=(0, 8))
        lcanvas = tk.Canvas(list_wrap, bg=CARD, highlightthickness=0, bd=0, takefocus=0)
        lsb = ttk.Scrollbar(list_wrap, orient='vertical', command=lcanvas.yview, style='Dark.Vertical.TScrollbar')
        lcanvas.configure(yscrollcommand=lsb.set)
        lsb.pack(side='right', fill='y')
        lcanvas.pack(side='left', fill='both', expand=True)
        rows_frame = tk.Frame(lcanvas, bg=CARD)
        lwin = lcanvas.create_window((0, 0), window=rows_frame, anchor='nw')

        def _sync_list(e=None):
            lcanvas.update_idletasks()
            bbox = lcanvas.bbox('all')
            if bbox: lcanvas.configure(scrollregion=bbox)

        lcanvas.bind('<Configure>', lambda e: (lcanvas.itemconfigure(lwin, width=max(1, e.width)), _sync_list()))
        rows_frame.bind('<Configure>', _sync_list)

        def _on_list_wheel(e):
            if lcanvas.yview() == (0.0, 1.0): return
            delta = -1 * int(e.delta / 120) if e.delta else 0
            if delta: lcanvas.yview_scroll(delta, 'units')
        win.bind('<MouseWheel>', _on_list_wheel)

        if any(m['build_status'] == 'unverified' for m in items):
            tk.Label(win, text='Build ID status is Unverified until the game is extracted once (reads 0x50-byte NSO headers only).',
                     bg=BG, fg=FAINT, font=(FONT, 9), anchor='w').pack(fill='x', padx=20, pady=(0, 4))

        foot = tk.Frame(win, bg=BG); foot.pack(fill='x', padx=20, pady=(4, 16))
        summary_lbl = tk.Label(foot, text='', bg=BG, fg=MUTED, font=(FONT, 9), anchor='w')
        summary_lbl.pack(side='left')

        TYPE_LABELS = {'both': 'Code + RomFS', 'code': 'Code', 'romfs': 'RomFS'}
        STATUS_STYLE = {
            'matched': ('Matched', OK, RES_BG),
            'mismatched': ('Mismatched', BAD, FIELD),
            'unverified': ('Unverified', MUTED, FIELD),
            'none': ('—', FAINT, CARD),
        }

        def update_counter(*_):
            en = sum(1 for it in items if it['var'].get())
            tot = len(items)
            summary_lbl.configure(text=f'{en} of {tot} mod{"s" if tot != 1 else ""} enabled')

        def move(idx, delta):
            nxt = idx + delta
            if 0 <= nxt < len(items):
                items[idx], items[nxt] = items[nxt], items[idx]
                render()

        def set_all(val):
            for it in items: it['var'].set(val)
            update_counter()

        def reset_order():
            items.sort(key=lambda it: (it['id'].casefold(), it['id']))
            render()

        def render():
            for w in rows_frame.winfo_children(): w.destroy()
            win._rows = []
            for idx, it in enumerate(items):
                row = tk.Frame(rows_frame, bg=CARD, padx=12, pady=8)
                row.pack(fill='x')
                row.columnconfigure(0, weight=1)
                for ci, ms in enumerate(COL_MINSIZES[1:], start=1):
                    row.columnconfigure(ci, minsize=ms)
                cb = tk.Checkbutton(row, text=it['name'], variable=it['var'], command=update_counter,
                                    bg=CARD, fg=TEXT, selectcolor=FIELD, activebackground=CARD, activeforeground=TEXT,
                                    font=(FONT, 10, 'bold'), anchor='w', **focus_style(CARD))
                cb.grid(row=0, column=0, sticky='ew', padx=(0, 8))

                t_lbl = tk.Label(row, text=TYPE_LABELS.get(it['content_type'], it['content_type']),
                                 bg=FIELD_HI, fg=TEXT, font=(FONT, 8, 'bold'), padx=8, pady=2)
                t_lbl.grid(row=0, column=1, sticky='ew', padx=4)

                pc = it['patch_count']
                p_txt = f'{pc} patch' if pc == 1 else (f'{pc} patches' if pc > 1 else '—')
                p_lbl = tk.Label(row, text=p_txt, bg=CARD, fg=MUTED if pc else FAINT, font=(FONT, 9), anchor='w')
                p_lbl.grid(row=0, column=2, sticky='ew', padx=6)

                st_txt, st_fg, st_bg = STATUS_STYLE.get(it['build_status'], ('—', FAINT, CARD))
                b_lbl = tk.Label(row, text=st_txt, bg=st_bg, fg=st_fg, font=(FONT, 8, 'bold'), padx=8, pady=2)
                b_lbl.grid(row=0, column=3, sticky='ew', padx=4)

                ord_f = tk.Frame(row, bg=CARD)
                ord_f.grid(row=0, column=4, sticky='e', padx=(4, 0))
                up_btn = tk.Button(ord_f, text='▲', command=lambda i=idx: move(i, -1),
                                   state='disabled' if idx == 0 else 'normal',
                                   bg=FIELD, fg=TEXT, disabledforeground=FAINT,
                                   activebackground=FIELD_HI, activeforeground=PINK_HI,
                                   font=(FONT, 8, 'bold'), relief='flat', bd=0, padx=7, pady=2,
                                   cursor='arrow' if idx == 0 else 'hand2', **focus_style(CARD))
                up_btn.pack(side='left', padx=(0, 4))
                dn_btn = tk.Button(ord_f, text='▼', command=lambda i=idx: move(i, 1),
                                   state='disabled' if idx == len(items) - 1 else 'normal',
                                   bg=FIELD, fg=TEXT, disabledforeground=FAINT,
                                   activebackground=FIELD_HI, activeforeground=PINK_HI,
                                   font=(FONT, 8, 'bold'), relief='flat', bd=0, padx=7, pady=2,
                                   cursor='arrow' if idx == len(items) - 1 else 'hand2', **focus_style(CARD))
                dn_btn.pack(side='left')
                tk.Frame(rows_frame, bg=FIELD, height=1).pack(fill='x', padx=12)
                win._rows.append(dict(id=it['id'], name=it['name'], var=it['var'], status=st_txt,
                                      content_type=it['content_type'], patch_count=pc,
                                      up_btn=up_btn, dn_btn=dn_btn, badge=b_lbl))
            update_counter()
            _sync_list()

        def save():
            self.mods_order = [it['id'] for it in items]
            self.mods_selected = [it['id'] for it in items if it['var'].get()]
            self._save_prefs()
            if self.files:
                gid = library.key(self.files)
                if gid in self.library.games:
                    self.library.games[gid]['options']['mods_selected'] = copy.deepcopy(self.mods_selected)
                    self.library.games[gid]['options']['mods_order'] = copy.deepcopy(self.mods_order)
                    self.library.save()
            self._update_mods_summary()
            win.destroy()

        Link(foot, 'Enable all', lambda: set_all(True), bg=BG, color=MUTED).pack(side='left', padx=(14, 4))
        Link(foot, 'Disable all', lambda: set_all(False), bg=BG, color=MUTED).pack(side='left', padx=4)
        Link(foot, 'Reset order', reset_order, bg=BG, color=MUTED).pack(side='left', padx=4)

        tk.Button(foot, text='Save', command=save, bg=PINK_LO, activebackground=PINK_ACT,
                  activeforeground=TEXT, fg=TEXT, font=(FONT, 10, 'bold'), relief='flat', bd=0,
                  padx=16, pady=6, cursor='hand2', **focus_style(BG)).pack(side='right')
        tk.Button(foot, text='Cancel', command=win.destroy, bg=FIELD, activebackground=FIELD_HI,
                  activeforeground=TEXT, fg=TEXT, font=(FONT, 10, 'bold'), relief='flat', bd=0,
                  padx=14, pady=6, cursor='hand2', **focus_style(BG)).pack(side='right', padx=(0, 8))

        win.bind('<Escape>', lambda e: win.destroy())
        win._items = items
        win._move = move
        win._save = save
        win._summary_lbl = summary_lbl
        render()
        return win

    def _on_drop(self, paths):
        if self._is_busy(): return
        added = False
        dropped_dirs = []
        for raw in paths:
            p = Path(raw)
            if p.is_file():
                ext = p.suffix.lower()
                if ext in GAME_EXT:
                    if any(Path(x).is_dir() for x in self.files):
                        self.files = []
                    sp = str(p)
                    if sp not in self.files: self.files.append(sp); added = True
                elif ext == '.keys' or p.name.lower() == 'prod.keys':
                    self.keys = str(p); added = True
                elif ext in ('.png', '.jpg', '.jpeg') and self.adv_open:
                    self.icon_var.set(str(p))
            elif p.is_dir():
                if library.is_game_folder(p):
                    sp = str(p)
                    if self.files != [sp]:
                        self._apply_options({})
                        self.files = [sp]
                    added = True
                elif library.is_mods_folder(p):
                    self.mods_var.set(str(p)); self._update_mods_summary()
                else:
                    if library.is_game_folder(p):
                        sp = str(p)
                        if self.files != [sp]:
                            self._apply_options({})
                            self.files = [sp]
                        added = True
                    else:
                        dropped_dirs.append(str(p))
        if added:
            self._after_pick()
        for folder in dropped_dirs:
            self._inspect_picked_folder(folder, from_drop=True)

    def _refresh(self):
        self._queue_label()
        self._remove_btns = []
        for wdg in self.rows.winfo_children(): wdg.destroy()
        if not self.files:
            self.rows.pack_forget(); self.drop.pack(fill='x'); self.more.pack_forget()
        else:
            self.drop.pack_forget(); self.rows.pack(fill='x'); self.more.pack(side='right')
            for i, f in enumerate(self.files):
                p = Path(f); r = Surface(self.rows, pad=10, radius=12, fill=FIELD, outline=BORDER, bg=CARD); r.pack(fill='x', pady=(0, 6))
                rb = r.body; rb.configure(bg=FIELD)
                if p.is_dir():
                    kind = 'BLD' if library.is_existing_build_folder(p) else 'DUMP'
                    size_txt = 'Existing build folder' if kind == 'BLD' else 'Extracted dump folder'
                else:
                    tid = title_id([f])   # base titles end in 000, updates in 800, DLC in anything else
                    kind = (p.suffix[1:].upper() if not tid else 'BASE' if tid.endswith('000') else 'UPD' if tid.endswith('800') else 'DLC')
                    size_txt = human(p.stat().st_size) if p.exists() else 'missing'
                Badge(rb, kind, bg=FIELD, size=32).pack(side='left')
                x = tk.Label(rb, text='✕', bg=FIELD, fg=FAINT, font=(FONT, 10), cursor='hand2',
                             padx=8, pady=4, takefocus=1, **focus_style(FIELD)); x.pack(side='right', padx=(10, 4))
                x.bind('<Button-1>', lambda e, i=i: not self._is_busy() and self._remove(i))
                x.bind('<Enter>', lambda e, x=x: not self._is_busy() and x.configure(fg=BAD))
                x.bind('<Leave>', lambda e, x=x: x.configure(fg=DISABLED_FG if self._is_busy() else FAINT))
                x.bind('<FocusIn>', lambda e, x=x: not self._is_busy() and x.configure(fg=BAD))
                x.bind('<FocusOut>', lambda e, x=x: x.configure(fg=DISABLED_FG if self._is_busy() else FAINT))
                self._remove_btns.append(x)
                tk.Label(rb, text=size_txt, bg=FIELD, fg=MUTED, font=(FONT, 9)).pack(side='right')
                name_lbl = tk.Label(rb, text=p.name, bg=FIELD, fg=TEXT, font=(FONT, 10), anchor='w')
                bind_responsive_text(name_lbl, mode='middle', min_width=80, pad=4)
                name_lbl.pack(side='left', padx=12, fill='x', expand=True)
        for wdg in self.key_row.winfo_children(): wdg.destroy()
        r = Surface(self.key_row, pad=10, radius=12, fill=FIELD, outline=BORDER, bg=CARD); r.pack(fill='x')
        rb = r.body; rb.configure(bg=FIELD)
        needs_keys = library.requires_keys(self.files)
        self.key_check = self.key_lbl = None
        if self.keys:
            Badge(rb, 'KEY', bg=FIELD, size=32).pack(side='left')
            self.key_check = tk.Label(rb, text='✓', bg=FIELD, fg=OK, font=(FONT, 11, 'bold')); self.key_check.pack(side='right', padx=4)
            self.key_lbl = tk.Label(rb, text=self.keys, bg=FIELD, fg=TEXT, font=(FONT, 10), anchor='w')
            bind_responsive_text(self.key_lbl, mode='middle', min_width=80, pad=4)
            self.key_lbl.pack(side='left', padx=12, fill='x', expand=True)
        elif self.files and not needs_keys:
            Badge(rb, 'KEY', bg=FIELD, size=32, fill=FIELD_HI, fg=OK).pack(side='left')
            self.key_lbl = tk.Label(rb, text='Optional for this input (not required)', bg=FIELD, fg=OK, font=(FONT, 10), anchor='w')
            self.key_lbl.pack(side='left', padx=12)
        else:
            Badge(rb, 'KEY', bg=FIELD, size=32, fill=FIELD_HI, fg=FAINT).pack(side='left')
            self.key_lbl = tk.Label(rb, text='No prod.keys selected yet', bg=FIELD, fg=FAINT, font=(FONT, 10), anchor='w', justify='left')
            self.key_lbl.pack(side='left', padx=12, fill='x', expand=True)
            bind_wrap(self.key_lbl, self.key_lbl, pad=4, min_width=100)
        for i, tl in enumerate(self.tiles): tl.select(i == int(self.split))
        for i, tl in enumerate(self.iml_tiles): tl.select(i == int(not self.iml))
        if hasattr(self, 'delete_extracted_chk'):
            if self.split or self._is_busy():
                self.delete_extracted_chk.configure(state='disabled', fg=FAINT)
                if self.split:
                    self.delete_extracted_hint.configure(text='Unavailable with App + RomFS.img (separate RomFS builds require extracted files).')
            else:
                self.delete_extracted_chk.configure(state='normal', fg=TEXT)
                self.delete_extracted_hint.configure(text='Removes <TitleID>_build/extract/ after the IPA finishes (--no-keep-extracted).')
        if self.out: set_responsive_text(self.out_lbl, f'Saves to  {self.out}'); self.out_reset.pack(side='left')
        elif self.split: set_responsive_text(self.out_lbl, 'IPA beside your game files; RomFS.img in <TitleID>_build'); self.out_reset.pack_forget()
        else: set_responsive_text(self.out_lbl, 'The IPA is saved next to your game files'); self.out_reset.pack_forget()
        self._sync_out_wrap()
        self._update_mods_summary()
        self._refresh_compat()
        self._sync_controls()
        self.after_idle(self._fit_all)

    def _refresh_compat(self):
        for wdg in self.compat_card.body.winfo_children():
            wdg.destroy()
        info = library.assess_compatibility(self.files, split=self.split, root=REPO)
        self.compat_warnings = info['warnings']
        if not self.compat_warnings:
            self.compat_card.pack_forget()
            return
        cb = self.compat_card.body
        head = tk.Frame(cb, bg=WARN_BG)
        head.pack(fill='x')
        tk.Label(head, text='⚠', bg=WARN_BG, fg=WARN, font=(FONT_D, 13, 'bold')).pack(side='left', padx=(0, 8))
        count = len(self.compat_warnings)
        heading = 'Pre-build compatibility notice' if count == 1 else f'Pre-build compatibility notices ({count})'
        tk.Label(head, text=heading, bg=WARN_BG, fg=TEXT, font=(FONT, 10, 'bold'), anchor='w').pack(side='left', fill='x', expand=True)
        for item in self.compat_warnings:
            row = tk.Frame(cb, bg=WARN_BG)
            row.pack(fill='x', pady=(8, 0))
            tk.Label(row, text=item['title'], bg=WARN_BG, fg=WARN, font=(FONT, 9, 'bold'), anchor='w').pack(fill='x')
            detail = tk.Label(row, text=item['detail'], bg=WARN_BG, fg=TEXT, font=(FONT, 9), anchor='w', justify='left')
            detail.pack(fill='x', pady=(2, 0))
            row.bind('<Configure>', lambda e, lbl=detail: lbl.configure(wraplength=max(200, e.width - 4)))
            if item.get('action') == 'switch_split':
                act = tk.Frame(row, bg=WARN_BG)
                act.pack(fill='x', pady=(6, 0))
                Ghost(act, 'Switch to App + data folder', lambda: self._set_split(True), bg=WARN_BG, height=30).pack(side='left')
        self.compat_card.pack(fill='x', pady=(0, 12), before=self.btn)

    # ---- pickers ----
    def _initial(self): return self.s.get('dir') or str(Path.home())

    def _add_files(self):
        if self._is_busy(): return
        fs = filedialog.askopenfilenames(title='Choose game files', initialdir=self._initial(), filetypes=[('Switch / Switch 2 games', '*.nsp *.xci *.nsz *.xcz *.nup'), ('All files', '*.*')])
        if fs:
            self.s['dir'] = str(Path(fs[0]).parent)
            if any(Path(x).is_dir() for x in self.files):
                self.files = []
            for f in fs:
                if str(Path(f)) not in self.files: self.files.append(str(Path(f)))
            self._after_pick()

    def _add_folder(self):
        if self._is_busy(): return
        d = filedialog.askdirectory(title='Choose the game folder', initialdir=self._initial())
        if not d: return
        p = Path(d)
        self.s['dir'] = d
        if library.is_game_folder(p):
            sp = str(p)
            if self.files != [sp]:
                self._apply_options({})
                self.files = [sp]
            self._after_pick()
            return
        self._inspect_picked_folder(d, from_drop=False)

    def _inspect_picked_folder(self, folder, from_drop=False):
        if self._is_busy(): return
        folder_path = str(Path(folder))
        self.live.configure(text=f'Scanning {Path(folder_path).name}…')

        def worker():
            try:
                direct = sorted(str(p) for p in Path(folder_path).iterdir() if p.is_file() and p.suffix.lower() in GAME_EXT)
            except OSError:
                direct = []
            result = library.discover([folder_path], prefs={})
            self.q.put(('folder_pick', (folder_path, from_drop, result, direct)))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_folder_pick(self, folder, from_drop, result, direct):
        if self._is_busy(): return
        games = result.get('games', [])
        skipped = result.get('skipped', [])
        folder_resolved = library._canonical_path(folder)
        has_nested = any(
            library._canonical_path(Path(f).parent) != folder_resolved
            for g in games for f in g.get('files', [])
        )
        if len(games) > 1 or (len(games) == 1 and has_nested):
            self.live.configure(text='')
            count = len(games)
            noun = 'game' if count == 1 else 'games'
            heading = 'Multiple games found' if count > 1 else 'Nested game folder'
            detail = (
                f'Found {count} {noun} in:\n{folder}\n\n'
                'Add this folder to Library scan folders and import all discovered games?'
            )
            if messagebox.askyesno(heading, detail):
                self._add_scan_folder(folder, rescan=False)
                summary = self.library.reconcile(games, roots=[folder])
                self._scan_status = self._format_scan_status(summary, len(skipped))
                self._queue_label()
                self._browse('Library')
                return
            if len(games) == 1:
                chosen = list(games[0]['files'])
                if from_drop:
                    for f in chosen:
                        if f not in self.files: self.files.append(f)
                else:
                    if not set(chosen).intersection(self.files): self._apply_options({})
                    self.files = chosen
                if not self.keys and (Path(folder) / 'prod.keys').is_file():
                    self.keys = str(Path(folder) / 'prod.keys')
                self._after_pick()
            return

        if not direct:
            self.live.configure(text='')
            if not from_drop:
                messagebox.showwarning('No game files', f'No NSP / XCI / NSZ / XCZ / NUP files, extracted dump, or build folder in\n{folder}')
            return

        self.live.configure(text='')
        if from_drop:
            added = False
            if any(Path(x).is_dir() for x in self.files):
                self.files = []
            for f in direct:
                if f not in self.files: self.files.append(f); added = True
            if not self.keys and (Path(folder) / 'prod.keys').is_file():
                self.keys = str(Path(folder) / 'prod.keys'); added = True
            if added:
                self._after_pick()
        else:
            if not set(direct).intersection(self.files): self._apply_options({})
            self.files = direct
            if not self.keys and (Path(folder) / 'prod.keys').is_file():
                self.keys = str(Path(folder) / 'prod.keys')
            self._after_pick()

    def _hide_cards(self):
        self.result.pack_forget()
        self.cap_card.pack_forget()
        self.err_card.pack_forget()

    def _after_pick(self):
        if self.files:
            cid = library.key(self.files)
            game = self.library.games.get(cid)
            if game:
                if self._loaded_id != cid:
                    self._apply_options(game['options'])
                    self._loaded_id = cid
                self.library.sync_selection(self.files)
            else:
                self._loaded_id = None
        else:
            self._loaded_id = None
        if not self.keys and library.requires_keys(self.files):
            for f in self.files:
                k = Path(f).parent / 'prod.keys'
                if k.is_file(): self.keys = str(k); break
        self._hide_cards(); self._refresh()

    def _remove(self, i):
        if self._is_busy(): return
        del self.files[i]
        if not self.files: self._apply_options({})
        self._after_pick()

    def _pick_keys(self):
        if self._is_busy(): return
        f = filedialog.askopenfilename(title='Choose prod.keys', initialdir=str(Path(self.keys).parent) if self.keys else self._initial(), filetypes=[('Keys', '*.keys'), ('All files', '*.*')])
        if f: self.keys = str(Path(f)); self._hide_cards(); self._refresh()

    def _pick_out(self):
        if self._is_busy(): return
        f = filedialog.asksaveasfilename(title='Save the IPA as', defaultextension='.ipa', filetypes=[('IPA', '*.ipa')], initialdir=self._initial())
        if f:
            self.out = str(Path(f))
            self.s['out'] = self.out
            save_settings(self.s)
            self._refresh()

    def _reset_out(self):
        if self._is_busy(): return
        self.out = ''
        self.s['out'] = ''
        save_settings(self.s)
        self._refresh()

    def _set_split(self, v):
        if self._is_busy(): return
        self.split = v; self.s['split'] = v; save_settings(self.s); self._refresh()

    def _set_iml(self, v):
        if self._is_busy(): return
        self.iml = v; self.s['iml'] = v; save_settings(self.s); self._refresh()

    def _sync_scroll(self):
        self._canvas.update_idletasks()
        bbox = self._canvas.bbox('all')
        if bbox:
            self._canvas.configure(scrollregion=bbox)

    def _on_focus_in(self, event):
        w = event.widget
        if not isinstance(w, tk.Misc):
            return
        inner_prefix = str(self._inner) + '.'
        if not str(w).startswith(inner_prefix):
            return
        self._scroll_into_view(w)

    def _scroll_into_view(self, widget):
        try:
            if not widget.winfo_exists() or not widget.winfo_ismapped():
                return
            bbox = self._canvas.bbox('all')
            if not bbox:
                return
            content_height = bbox[3] - bbox[1]
            top_frac, bot_frac = self._canvas.yview()
            widget_top = widget.winfo_rooty() - self._inner.winfo_rooty()
            widget_bottom = widget_top + widget.winfo_height()
            frac = scroll_into_view_fraction(widget_top, widget_bottom, content_height, top_frac, bot_frac)
            if frac is not None:
                self._canvas.yview_moveto(frac)
        except tk.TclError:
            pass

    def _on_key_scroll(self, event):
        w = event.widget
        if not isinstance(w, tk.Misc):
            return
        try:
            if w.winfo_toplevel() != self or self._canvas.yview() == (0.0, 1.0):
                return
            cls = w.winfo_class()
        except tk.TclError:
            return
        if event.keysym in ('Prior', 'Next'):
            if cls in ('Text', 'Listbox', 'TCombobox', 'Treeview'):
                return
            self._canvas.yview_scroll(-1 if event.keysym == 'Prior' else 1, 'pages')
            return 'break'
        if event.keysym in ('Up', 'Down'):
            if cls in ('Entry', 'TEntry', 'Text', 'Listbox', 'TCombobox', 'Treeview'):
                return
            self._canvas.yview_scroll(-1 if event.keysym == 'Up' else 1, 'units')
            return 'break'

    def _fit_all(self):
        Surface.fit_all(self)
        self._sync_scroll()

    def _toggle_details(self):
        self.details = not self.details
        if self.details: self.det.pack(fill='both', expand=True, pady=(12, 0)); self.det_link.configure(text='Hide details')
        else: self.det.pack_forget(); self.det_link.configure(text='Show details')
        self.after_idle(self._fit_all)

    # ---- local library and sequential builds ----
    def _apply_options(self, options):
        for k, default in library.GAME_DEFAULTS.items():
            value = options.get(k, default)
            if k in ('mods_selected', 'mods_order'):
                setattr(self, k, copy.deepcopy(value))
            else:
                getattr(self, {'mods_dir': 'mods'}.get(k, k) + '_var').set(value)
        for k, default in library.GLOBAL_DEFAULTS.items():
            value = options.get(k, self.s.get(k, default))
            if k in ('iml', 'split'):
                setattr(self, k, bool(value))
            elif k == 'out':
                self.out = value or ''
            else:
                var = getattr(self, {'pso_ios_min': 'pso_min'}.get(k, k) + '_var')
                var.set(bool(value) if k in ('show_fps', 'achievements', 'mods_enabled', 'shader_files', 'msl_external', 'delete_extracted') else value)
        self.clean_obj_var.set(False)

    def _load_game(self, game, from_queue=False):
        if (self.proc or self.staging or self.maintenance) if from_queue else self._is_busy(): return
        self.files = game['files'].copy()
        self._loaded_id = game.get('id') if self.files else None
        self._apply_options(game['options'])
        if self.files and not self.keys:
            candidate = Path(self.files[0]).parent / 'prod.keys'
            if candidate.is_file(): self.keys = str(candidate)
        self._hide_cards()
        self.live.configure(text=game.get('name', ''))
        self._refresh()

    def _new_game(self):
        if not self._is_busy():
            self._load_game(dict(files=[], options={}))

    def _remember(self, enqueue=False):
        if self._is_busy(): return
        self._save_prefs()
        try:
            game = self.library.remember(library.selection(self.files, self.s))
            self._loaded_id = game['id']
            if enqueue: self.library.enqueue(game)
        except (ValueError, OSError) as exc:
            messagebox.showwarning('Game library', str(exc)); return
        self.live.configure(text=('Queued  ·  ' if enqueue else 'Saved  ·  ') + game['name'])
        self._queue_label()

    def _queue_label(self):
        self.queue_link.configure(text=f'Queue  {len(self.library.queue)}')
        if self.browser and self.browser.winfo_exists(): self.browser.redraw()

    def _next(self):
        if self.proc or self.staging or self.maintenance or not self.running_queue: return
        if not self.library.queue:
            self.running_queue = False
            self.live.configure(text='Queue finished. Open History for results.')
            self._queue_label()
            self._sync_controls()
            return
        job = self.library.queue[0]
        self._load_game(job, from_queue=True)
        if not self._start(queued=True):
            self.running_queue = False
            if self._missing_required_tools():
                self.live.configure(text='Queue paused. Install missing tools and resume.')
            else:
                self.live.configure(text='Queue paused. Check the first game and resume.')
            self._queue_label()
            self._sync_controls()

    def _tick(self):
        if self.proc and self.current:
            elapsed = time.time() - self.started
            eta = self.library.estimate(self.current['id'], elapsed)
            left = f'    About {duration(eta)} left based on history' if eta else ''
            count = f'    {max(0, len(self.library.queue) - 1)} waiting' if self.queued_job else ''
            self.live.configure(text=f'{self.current["name"]}    {duration(elapsed)} elapsed{left}{count}')
        self.after(1000, self._tick)

    # ---- watched scan folders & background library scan ----
    def _normalize_scan_folders(self, folders):
        if not isinstance(folders, list):
            return []
        result, seen = [], set()
        for raw in folders:
            if not isinstance(raw, str) or not raw.strip():
                continue
            p = str(Path(raw.strip()))
            canon = library._canonical_path(p)
            if canon not in seen:
                seen.add(canon)
                result.append(p)
        return result

    def _format_scan_status(self, summary, skipped_count):
        total = summary.get('total', 0)
        added = summary.get('added', 0)
        updated = summary.get('updated', 0)
        if total == 0 and skipped_count == 0:
            return 'No games found in scan folders'
        parts = [f'{total} {"game" if total == 1 else "games"} found']
        if added:
            parts.append(f'{added} added')
        if updated:
            parts.append(f'{updated} updated')
        if skipped_count:
            parts.append(f'{skipped_count} skipped')
        return '  ·  '.join(parts)

    def _add_scan_folder(self, folder, rescan=True):
        if not folder or not str(folder).strip():
            return False
        p = str(Path(str(folder).strip()))
        canon = library._canonical_path(p)
        if any(library._canonical_path(existing) == canon for existing in self.scan_folders):
            if rescan:
                self._start_library_scan()
            return False
        self.scan_folders.append(p)
        self.s['scan_folders'] = list(self.scan_folders)
        save_settings(self.s)
        self._update_library_scan_ui()
        if rescan:
            self._start_library_scan()
        return True

    def _remove_scan_folder(self, folder):
        canon = library._canonical_path(folder)
        before = len(self.scan_folders)
        self.scan_folders = [f for f in self.scan_folders if library._canonical_path(f) != canon]
        if len(self.scan_folders) == before:
            return
        self.s['scan_folders'] = list(self.scan_folders)
        save_settings(self.s)
        self._update_library_scan_ui()
        self._start_library_scan()

    def _start_library_scan(self):
        self._scan_gen += 1
        gen = self._scan_gen
        folders = list(self.scan_folders)
        if not folders:
            self._scanning = False
            self._scan_status = 'No scan folders configured'
            self._update_library_scan_ui()
            return
        self._scanning = True
        n = len(folders)
        self._scan_status = f'Scanning {n} {"folder" if n == 1 else "folders"}…'
        self._update_library_scan_ui()

        def worker():
            result = library.discover(
                folders,
                prefs={},
                is_cancelled=lambda: self._scan_gen != gen,
            )
            if self._scan_gen != gen:
                return
            self.q.put(('scan', (gen, folders, result)))

        threading.Thread(target=worker, daemon=True).start()

    def _scan_done(self, gen, folders, result):
        if gen != self._scan_gen or result.get('cancelled'):
            return
        self._scanning = False
        summary = self.library.reconcile(result.get('games', []), roots=folders)
        self._scan_status = self._format_scan_status(summary, len(result.get('skipped', [])))
        self._update_library_scan_ui()
        if self.browser and self.browser.winfo_exists():
            self.browser.redraw()

    def _update_library_scan_ui(self):
        if self.browser and self.browser.winfo_exists() and hasattr(self.browser, 'update_scan_ui'):
            self.browser.update_scan_ui()

    def _browse(self, tab):
        if self.browser and self.browser.winfo_exists():
            try:
                cur = self.focus_get()
                if cur is not None and cur.winfo_toplevel() == self:
                    self.browser._opener = cur
            except (KeyError, tk.TclError):
                pass
            self.browser.lift()
            self.browser.set_tab(tab, focus_target='table')
            return self.browser
        win = self.browser = AccessibleDialog(
            self, title='NXNative  ·  ' + tab, geometry='930x555', minsize=(750, 440), bg=BG,
            on_close=lambda: setattr(self, 'browser', None),
        )
        state = {'tab': tab}
        head = tk.Frame(win, bg=BG); head.pack(fill='x', padx=20, pady=(18, 10))
        tabs = {}
        for label in ('Library', 'Queue', 'History'):
            tf = tk.Frame(head, bg=BG); tf.pack(side='left', padx=(0, 20))
            lnk = Link(tf, label, lambda page=label: set_tab(page, focus_target='tab'), bg=BG, size=12,
                       color=MUTED, weight='normal')
            lnk.pack(side='top')
            bar_f = tk.Frame(tf, height=2, bg=BG)
            bar_f.pack(side='top', fill='x', pady=(2, 0))
            tabs[label] = (lnk, bar_f)
        query = tk.StringVar(win)
        search_f = tk.Frame(head, bg=BG)
        tk.Label(search_f, text='Search', bg=BG, fg=MUTED, font=(FONT, 9)).pack(side='left', padx=(0, 10))
        self._entry(search_f, query).pack(side='left', ipady=5)

        scan_bar = tk.Frame(win, bg=BG)
        scan_status_lbl = tk.Label(scan_bar, text='', bg=BG, fg=MUTED, font=(FONT, 9), anchor='w')
        scan_status_lbl.pack(side='left', fill='x', expand=True)

        def toggle_folders():
            self._scan_folders_open = not self._scan_folders_open
            update_scan_ui()

        def trigger_rescan():
            if not self.scan_folders:
                self._scan_folders_open = True
                update_scan_ui()
            self._start_library_scan()

        def pick_scan_folder():
            d = filedialog.askdirectory(title='Add library scan folder', initialdir=self._initial(), parent=win)
            if d:
                self.s['dir'] = d
                self._add_scan_folder(d, rescan=True)

        rescan_btn = tk.Button(scan_bar, text='Rescan', command=trigger_rescan, bg=FIELD,
                               activebackground=FIELD_HI, activeforeground=TEXT, fg=TEXT,
                               font=(FONT, 9, 'bold'), relief='flat', borderwidth=0, padx=12, pady=5,
                               cursor='hand2', **focus_style(BG))
        rescan_btn.pack(side='right')
        scan_folders_btn = tk.Button(scan_bar, text='Scan folders', command=toggle_folders, bg=FIELD,
                                     activebackground=FIELD_HI, activeforeground=TEXT, fg=TEXT,
                                     font=(FONT, 9, 'bold'), relief='flat', borderwidth=0, padx=12, pady=5,
                                     cursor='hand2', **focus_style(BG))
        scan_folders_btn.pack(side='right', padx=(0, 8))

        folders_panel = tk.Frame(win, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        fp_head = tk.Frame(folders_panel, bg=CARD)
        fp_head.pack(fill='x', padx=14, pady=(10, 6))
        tk.Label(fp_head, text='Library scan folders', bg=CARD, fg=TEXT, font=(FONT, 10, 'bold')).pack(side='left')
        tk.Button(fp_head, text='Add folder…', command=pick_scan_folder, bg=PINK_LO,
                  activebackground=PINK_ACT, activeforeground=TEXT, fg=TEXT,
                  font=(FONT, 9, 'bold'), relief='flat', borderwidth=0, padx=10, pady=4,
                  cursor='hand2', **focus_style(CARD)).pack(side='right')
        folders_list = tk.Frame(folders_panel, bg=CARD)
        folders_list.pack(fill='x', padx=14, pady=(0, 10))
        win.scan_status_lbl = scan_status_lbl
        win.scan_folders_btn = scan_folders_btn
        win.rescan_btn = rescan_btn
        win.folders_panel = folders_panel
        body = tk.Frame(win, bg=BG); body.pack(fill='both', expand=True, padx=20)
        footer = tk.Frame(win, bg=BG); footer.pack(side='bottom', fill='x', padx=20, pady=16, before=body)
        row_h = treeview_rowheight(font_linespace(win, (FONT, 10)))
        right_w = max(252, min(320, int(round(row_h * 6))))
        right_outer = tk.Frame(body, bg=CARD, width=right_w)
        right_outer.pack(side='right', fill='y', padx=(14, 0)); right_outer.pack_propagate(False)
        right_canvas = tk.Canvas(right_outer, bg=CARD, highlightthickness=0, bd=0, takefocus=0)
        right_sb = ttk.Scrollbar(right_outer, orient='vertical', command=right_canvas.yview, style='Dark.Vertical.TScrollbar')
        right_canvas.configure(yscrollcommand=right_sb.set)
        right_sb.pack(side='right', fill='y')
        right_canvas.pack(side='left', fill='both', expand=True)
        right = tk.Frame(right_canvas, bg=CARD)
        right_win = right_canvas.create_window((0, 0), window=right, anchor='nw')

        def _sync_right_scroll(e=None):
            if not right_canvas.winfo_exists(): return
            bbox = right_canvas.bbox('all')
            if bbox:
                right_canvas.configure(scrollregion=bbox)

        def _on_right_cfg(e):
            w = max(1, e.width)
            if int(float(right_canvas.itemcget(right_win, 'width') or 0)) != w:
                right_canvas.itemconfigure(right_win, width=w)
            _sync_right_scroll()

        def _on_right_wheel(e):
            if right_canvas.yview() == (0.0, 1.0): return
            delta = -1 * int(e.delta / 120) if e.delta else 0
            if delta: right_canvas.yview_scroll(delta, 'units')

        right_canvas.bind('<Configure>', _on_right_cfg)
        right.bind('<Configure>', _sync_right_scroll)
        right_canvas.bind('<MouseWheel>', _on_right_wheel)
        sty = ttk.Style(self)
        sty.configure('Games.Treeview', background=CARD, fieldbackground=CARD, foreground=TEXT, rowheight=row_h,
                      font=(FONT, 10), borderwidth=FOCUS_THICKNESS, bordercolor=BG, lightcolor=BG, darkcolor=BG, relief='flat')
        sty.map('Games.Treeview', background=[('selected', PINK_DEEP)], foreground=[('selected', PINK_HI)],
                bordercolor=[('focus', FOCUS_COLOR)], lightcolor=[('focus', FOCUS_COLOR)], darkcolor=[('focus', FOCUS_COLOR)])
        sty.configure('Games.Treeview.Heading', background=FIELD, foreground=MUTED, relief='flat', font=(FONT, 9))
        table = ttk.Treeview(body, show='headings', style='Games.Treeview')
        table.tag_configure('stale', background=WARN_BG, foreground=WARN)
        table.tag_configure('outdated', foreground=PINK_HI)
        table.tag_configure('other_branch', foreground=INFO)
        table.tag_configure('current', foreground=OK)
        table.tag_configure('missing', foreground=BAD)
        bar = ttk.Scrollbar(body, command=table.yview, style='Dark.Vertical.TScrollbar')
        table.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y'); table.pack(fill='both', expand=True)
        rows = {}
        freshness_map = {}
        checking_freshness = False
        refresh_gen = 0
        rebuild_btn = None
        lib = self.library

        def update_scan_ui():
            if not win.winfo_exists():
                return
            if state['tab'] != 'Library':
                if scan_bar.winfo_manager(): scan_bar.pack_forget()
                if folders_panel.winfo_manager(): folders_panel.pack_forget()
                return
            if not scan_bar.winfo_manager():
                scan_bar.pack(fill='x', padx=20, pady=(0, 10), before=body)
            count = len(self.scan_folders)
            status = self._scan_status
            if not status:
                status = (f'{count} scan {"folder" if count == 1 else "folders"} configured'
                          if count else 'No scan folders configured')
            scan_status_lbl.configure(text=status, fg=PINK_HI if self._scanning else MUTED)
            arrow = '▾' if self._scan_folders_open else '▸'
            scan_folders_btn.configure(text=f'Scan folders ({count}) {arrow}' if count else f'Scan folders {arrow}')
            if self._scan_folders_open:
                if not folders_panel.winfo_ismapped():
                    folders_panel.pack(fill='x', padx=20, pady=(0, 10), before=body)
                for child in folders_list.winfo_children():
                    child.destroy()
                if not self.scan_folders:
                    tk.Label(folders_list,
                             text='No scan folders yet. Click Add folder… to watch a Switch game directory (scanned up to 3 levels deep).',
                             bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w', justify='left').pack(fill='x', pady=2)
                else:
                    for folder in self.scan_folders:
                        row = tk.Frame(folders_list, bg=FIELD)
                        row.pack(fill='x', pady=2)
                        tk.Label(row, text=folder, bg=FIELD, fg=TEXT, font=(MONO, 9), anchor='w').pack(side='left', fill='x', expand=True, padx=10, pady=5)
                        tk.Button(row, text='Remove', command=lambda f=folder: self._remove_scan_folder(f),
                                  bg=FIELD, activebackground=FIELD_HI, activeforeground=BAD, fg=MUTED,
                                  font=(FONT, 9), relief='flat', borderwidth=0, padx=10, pady=4,
                                  cursor='hand2', **focus_style(FIELD)).pack(side='right', padx=4)
                    tk.Label(folders_list,
                             text='Removing a folder stops future scans without deleting saved library entries or build history.',
                             bg=CARD, fg=FAINT, font=(FONT, 8), anchor='w').pack(fill='x', pady=(4, 0))
            elif folders_panel.winfo_ismapped():
                folders_panel.pack_forget()

        def freshness_color(fr):
            if fr.kind == 'shaders_stale': return WARN
            if fr.kind in ('behind', 'different_commit'): return PINK_HI
            if fr.kind == 'not_in_history': return INFO
            if fr.kind == 'current': return OK
            return MUTED

        def selected():
            return [rows[k] for k in table.selection() if k in rows]

        def details(event=None):
            cur_tab = state['tab']
            for widget in right.winfo_children(): widget.destroy()
            right_canvas.yview_moveto(0)
            detail_body = tk.Frame(right, bg=CARD)
            detail_body.pack(fill='x', expand=True)
            detail_body.bind('<MouseWheel>', _on_right_wheel)
            games = selected()
            def line(text, color=TEXT, size=10):
                lbl = tk.Label(detail_body, text=text, justify='left', anchor='w', bg=CARD, fg=color, font=(FONT, size))
                lbl.pack(fill='x', padx=15, pady=3)
                lbl.bind('<MouseWheel>', _on_right_wheel)
                bind_wrap(detail_body, lbl, pad=30, min_width=100)
            if not games:
                line({'Library': 'Add a game folder with Scan folders, or choose game files in the builder and save them to your library.',
                      'Queue': 'Add a game from the builder or library to begin.',
                      'History': 'Finished builds will appear here.'}[cur_tab] if not rows else 'Select a game.', MUTED)
                right.update_idletasks(); _sync_right_scroll()
                return
            if len(games) > 1:
                line(f'{len(games)} games selected', PINK_HI, 13)
                line('Add them to the queue to build in order.', MUTED)
                right.update_idletasks(); _sync_right_scroll()
                return
            g = games[0]
            thumb = tk.Label(detail_body, bg=PINK_DEEP, fg=PINK_HI, font=(FONT_D, 24, 'bold'),
                             text=g['name'][:2].upper(), width=5, height=2)
            thumb.pack(anchor='w', padx=15, pady=(14, 8))
            thumb.bind('<MouseWheel>', _on_right_wheel)
            try:
                if cover := library.cover_path(g):
                    from PIL import Image, ImageTk
                    with Image.open(cover) as image:
                        image.thumbnail((104, 104))
                        thumb.photo = ImageTk.PhotoImage(image, master=win)
                        thumb.configure(image=thumb.photo, width=image.width, height=image.height)
            except (ImportError, OSError, ValueError, tk.TclError): pass
            line(g['name'], TEXT, 12)
            line(g['title_id'] or 'Title ID available after build', MUTED, 9)
            opt = g['options']
            line(('App + RomFS.img' if opt['split'] else 'Single IPA') + '  ·  ' + opt['lang'], PINK_HI)
            count = len(g['files'])
            if count == 1 and Path(g['files'][0]).is_dir():
                line(f'Folder: {g["files"][0]}', MUTED, 9)
            else:
                line(f'{count} {"file" if count == 1 else "files"} in {Path(g["files"][0]).parent}', MUTED, 9)
            if cur_tab == 'History':
                stages = g.get('stages', [])
                reused = sum(s['reused'] for s in stages)
                line(f'{duration(g["elapsed"])} elapsed  ·  {reused} stages reused', MUTED, 9)
                if g.get('error'): line(g['error'][:140], BAD, 9)
                for stage in sorted(stages, key=lambda s: -s['seconds'])[:3]:
                    line(f'{stage["name"]}   {stage["seconds"]:.1f} s', TEXT, 9)
            elif cur_tab == 'Library':
                fr = freshness_map.get(g['id'])
                if fr is not None and fr.kind != 'unknown':
                    line(fr.badge, freshness_color(fr), 10)
                    line(fr.summary, MUTED, 9)
                elif checking_freshness and g.get('ipa'):
                    line('Checking build freshness…', MUTED, 9)
                elif g.get('ipa') and Path(g['ipa']).is_file():
                    line('No build stamps to compare', MUTED, 9)
                line('Ctrl-click to select multiple games.', MUTED, 9)
            right.update_idletasks(); _sync_right_scroll()

        def update_rebuild_btn():
            if rebuild_btn is None or not rebuild_btn.winfo_exists(): return
            n = sum(1 for g in lib.games.values() if (fr := freshness_map.get(g['id'])) and fr.is_outdated)
            if n > 0:
                rebuild_btn.configure(text=f'Rebuild Outdated ({n})', state='normal', bg=WARN_LO,
                                      activebackground=WARN_ACT, fg=TEXT, cursor='hand2')
            else:
                rebuild_btn.configure(text='Rebuild Outdated', state='disabled', bg=FIELD,
                                      activebackground=FIELD, disabledforeground=FAINT, cursor='arrow')

        def redraw_table(*_):
            cur_tab = state['tab']
            old = table.selection()
            old_ids = [rows[k]['id'] for k in old if k in rows] if cur_tab in ('Library', 'Queue') else []
            table.delete(*table.get_children()); rows.clear()
            items = (list(lib.games.values()) if cur_tab == 'Library' else lib.queue if cur_tab == 'Queue' else lib.history)
            q_text = '' if cur_tab == 'Queue' else query.get().casefold()
            for i, g in enumerate(items):
                if q_text and q_text not in (g['name'] + ' ' + g['title_id']).casefold(): continue
                status = g.get('status', 'Saved')
                tags = ()
                if cur_tab == 'Queue':
                    status = 'Running' if i == 0 and self.queued_job else 'Waiting'
                elif cur_tab == 'Library':
                    if not all(Path(f).exists() for f in g['files']):
                        status, tags = 'Missing files', ('missing',)
                    elif (fr := freshness_map.get(g['id'])) and fr.kind != 'unknown':
                        status = fr.badge
                        if fr.kind == 'shaders_stale': tags = ('stale',)
                        elif fr.kind in ('behind', 'different_commit'): tags = ('outdated',)
                        elif fr.kind == 'not_in_history': tags = ('other_branch',)
                        elif fr.kind == 'current': tags = ('current',)
                when = time.strftime('%d %b %H:%M', time.localtime(g['when'])) if cur_tab == 'History' else duration(g.get('elapsed'))
                rows[str(i)] = g
                table.insert('', 'end', iid=str(i), values=(g['name'], g['version'] or '—', status, when), tags=tags)
            if rows:
                keep = ([k for k, g in rows.items() if g['id'] in old_ids] if cur_tab in ('Library', 'Queue')
                        else [k for k in old if k in rows])
                table.selection_set(keep or [next(iter(rows))])
            update_rebuild_btn()
            details()

        def refresh_freshness():
            nonlocal checking_freshness, refresh_gen
            if state['tab'] != 'Library': return
            refresh_gen += 1
            gen = refresh_gen
            snapshot = [(g['id'], g.get('ipa', '')) for g in lib.games.values()]
            checking_freshness = bool(any(ipa for _, ipa in snapshot))
            if not snapshot:
                freshness_map.clear()
                update_rebuild_btn()
                return

            def worker():
                results = {}
                try:
                    checkout = freshness.CheckoutState.read(REPO)
                    for gid, ipa in snapshot:
                        if ipa and Path(ipa).is_file():
                            app_chain, app_commit = freshness.read_ipa_stamps(ipa)
                            results[gid] = checkout.freshness(app_chain, app_commit)
                        else:
                            results[gid] = freshness.AppFreshness.unknown()
                except Exception:
                    results = {}

                def apply():
                    nonlocal checking_freshness
                    if not win.winfo_exists() or gen != refresh_gen: return
                    checking_freshness = False
                    freshness_map.clear()
                    freshness_map.update(results)
                    redraw_table()

                self.q.put(('browser', (win, apply)))

            threading.Thread(target=worker, daemon=True).start()

        def redraw(*_):
            redraw_table()
            if state['tab'] == 'Library':
                refresh_freshness()

        def open_game(*_):
            if state['tab'] == 'Queue': return
            if self._is_busy() or len(selected()) != 1: return
            self._load_game(selected()[0]); win.close()
            self._canvas.yview_moveto(0)

        def add():
            if self._is_busy() or not selected(): return
            try:
                for game in selected():
                    if game['id'] not in lib.games: lib.remember(dict(game))
                    lib.enqueue(game)
            except (ValueError, OSError) as e: messagebox.showwarning('Queue', str(e), parent=win)
            self._queue_label()
            if lib.queue: set_tab('Queue', focus_target='table')

        def active_id():
            if self.queued_job and self.current:
                return self.current['id']
            if self.running_queue and lib.queue:
                return lib.queue[0]['id']
            return None

        def rebuild_outdated():
            outdated = [g for g in lib.games.values() if (fr := freshness_map.get(g['id'])) and fr.is_outdated]
            if not outdated: return
            queued_ids = {q['id'] for q in lib.queue}
            queued_names, skipped_missing, skipped_queued, skipped_conflict = [], [], [], []
            for game in outdated:
                if game['id'] in queued_ids:
                    skipped_queued.append(game['name'])
                    continue
                if not game.get('files') or not all(Path(f).is_file() for f in game['files']):
                    skipped_missing.append(game['name'])
                    continue
                try:
                    lib.enqueue(game)
                    queued_ids.add(game['id'])
                    queued_names.append(game['name'])
                except (ValueError, OSError) as exc:
                    skipped_conflict.append(f'{game["name"]} ({exc})')
            self._queue_label()
            notes = []
            if queued_names:
                notes.append(f'Queued {len(queued_names)} outdated game{"s" if len(queued_names) != 1 else ""}.')
            else:
                notes.append('No outdated games were queued.')
            if skipped_missing:
                notes.append('Skipped (missing files): ' + ', '.join(skipped_missing))
            if skipped_queued:
                notes.append('Skipped (already in queue): ' + ', '.join(skipped_queued))
            if skipped_conflict:
                notes.append('Skipped (conflict): ' + ', '.join(skipped_conflict))
            if skipped_missing or skipped_queued or skipped_conflict or not queued_names:
                messagebox.showinfo('Rebuild Outdated', '\n'.join(notes), parent=win)
            if queued_names:
                self.live.configure(text=f'Queued {len(queued_names)} outdated game{"s" if len(queued_names) != 1 else ""} for rebuild')
                self._browse('Queue')

        def remove():
            if not selected(): return
            if state['tab'] == 'Queue':
                try:
                    lib.remove_queued(selected()[0]['id'], active_id=active_id())
                except (ValueError, OSError) as exc:
                    messagebox.showwarning('Queue', str(exc), parent=win)
                    return
                self._queue_label()
                return
            if self._is_busy(): return
            if not messagebox.askyesno('Forget selection', 'Remove from the library? Files, history and queued builds stay on disk.', parent=win): return
            for game in selected(): lib.games.pop(game['id'], None)
            lib.save(); self._queue_label()

        def move(delta):
            if not selected(): return
            try:
                lib.move_queued(selected()[0]['id'], delta, active_id=active_id())
            except (ValueError, OSError) as exc:
                messagebox.showwarning('Queue', str(exc), parent=win)
                return
            self._queue_label()

        def clear_queue():
            act = active_id()
            waiting = len([g for g in lib.queue if g['id'] != act]) if act else len(lib.queue)
            if not waiting: return
            try:
                lib.clear_queue(active_id=act)
            except OSError as exc:
                messagebox.showwarning('Queue', str(exc), parent=win)
                return
            self._queue_label()

        def run():
            if self.running_queue:
                self.running_queue = False
                self._sync_controls()
                set_tab('Queue', focus_target='table')
            elif lib.queue and not self._is_busy():
                win.close(); self.running_queue = True; self._sync_controls(); self._next()

        def reveal():
            if not selected(): return
            path = selected()[0].get('ipa')
            if path and Path(path).exists(): self._reveal_in_folder(path)
            else: messagebox.showinfo('Output', 'No IPA is available at the saved location.', parent=win)

        def logs():
            if not selected(): return
            folder = selected()[0].get('build')
            if folder and (Path(folder) / 'logs').is_dir(): self._reveal_in_folder(Path(folder) / 'logs')
            else: messagebox.showinfo('Logs', 'No stage logs are available for this build.', parent=win)

        def clean_build():
            if self._is_busy():
                messagebox.showinfo('Busy', 'Wait until the current task finishes.', parent=win); return
            games_sel = selected()
            if len(games_sel) != 1: return
            game = games_sel[0]
            folder = library.cleanable_build_folder(game)
            if folder is None:
                details()
                messagebox.showinfo('Clean build folder', 'This build folder cannot be deleted.', parent=win); return
            msg = (f'Delete the build folder of {game["name"]}?\n\n{folder}\n\n'
                   'Your game files and finished IPA stay in place. The next build will recreate this folder from extraction on, so it will take longer.')
            if not messagebox.askyesno('Clean build folder', msg, parent=win): return
            self.cleaning = True
            self._sync_controls()
            details()
            self.live.configure(text=f'Cleaning build folder  ·  {game["name"]}…')
            all_games = list(lib.games.values()) + list(lib.history)
            target_game = dict(game)
            def worker():
                err = None
                try: library.clean_build_folder(all_games, target_game)
                except OSError as exc: err = exc
                self.q.put(('cleaned', (win, target_game['name'], folder, err)))
            threading.Thread(target=worker, daemon=True).start()

        btns = {}
        def set_btn_state(btn, enabled, primary=False):
            if enabled:
                btn.configure(state='normal', cursor='hand2', bg=PINK_LO if primary else FIELD,
                              activebackground=PINK_ACT if primary else FIELD_HI,
                              activeforeground=TEXT, fg=TEXT)
            else:
                btn.configure(state='disabled', cursor='arrow', bg=DISABLED_BG,
                              activebackground=DISABLED_BG, activeforeground=DISABLED_FG,
                              fg=DISABLED_FG, disabledforeground=DISABLED_FG)

        def action(key, label, command, primary=False):
            b = tk.Button(footer, text=label, command=command, bg=PINK_LO if primary else FIELD,
                          activebackground=PINK_ACT if primary else FIELD_HI, activeforeground=TEXT, fg=TEXT,
                          disabledforeground=DISABLED_FG, font=(FONT, 10, 'bold'), relief='flat', borderwidth=0,
                          padx=12, pady=7, cursor='hand2', **focus_style(BG))
            b.pack(side='left', padx=(0, 8))
            btns[key] = (b, primary)
            return b

        def sync_buttons(*_):
            if not win.winfo_exists(): return
            sel = selected()
            busy = self._is_busy()
            cur_tab = state['tab']
            if cur_tab == 'Queue':
                if 'run' in btns:
                    b, pri = btns['run']
                    if self.running_queue:
                        b.configure(text='Pause after current')
                        set_btn_state(b, True, pri)
                    else:
                        b.configure(text='Run queue')
                        set_btn_state(b, bool(lib.queue) and not busy, pri)
                act = active_id()
                sel_waiting = bool(sel) and sel[0]['id'] != act
                if 'up' in btns:
                    set_btn_state(btns['up'][0], sel_waiting, btns['up'][1])
                if 'down' in btns:
                    set_btn_state(btns['down'][0], sel_waiting, btns['down'][1])
                if 'remove' in btns:
                    set_btn_state(btns['remove'][0], sel_waiting, btns['remove'][1])
                if 'clear' in btns:
                    waiting = [g for g in lib.queue if g['id'] != act] if act else lib.queue
                    set_btn_state(btns['clear'][0], bool(waiting), btns['clear'][1])
            else:
                if 'load' in btns:
                    set_btn_state(btns['load'][0], len(sel) == 1 and not busy, btns['load'][1])
                if 'add' in btns:
                    set_btn_state(btns['add'][0], bool(sel) and not busy, btns['add'][1])
                if 'ipa' in btns:
                    set_btn_state(btns['ipa'][0], bool(sel), btns['ipa'][1])
                if 'logs' in btns:
                    set_btn_state(btns['logs'][0], bool(sel), btns['logs'][1])
                if 'clean' in btns:
                    can_clean = len(sel) == 1 and not busy and library.cleanable_build_folder(sel[0]) is not None
                    set_btn_state(btns['clean'][0], can_clean, btns['clean'][1])
                if 'forget' in btns:
                    set_btn_state(btns['forget'][0], bool(sel) and not busy, btns['forget'][1])
                update_rebuild_btn()

        def set_tab(new_tab, focus_target='table'):
            nonlocal rebuild_btn
            state['tab'] = new_tab
            win.current_tab = new_tab
            win.title('NXNative  ·  ' + new_tab)
            for label, (lnk, bar_f) in tabs.items():
                active = label == new_tab
                lnk.base = PINK_HI if active else MUTED
                lnk.configure(fg=PINK_HI if (active or lnk._focused) else MUTED,
                              font=(FONT, 12, 'bold underline' if active else 'underline'))
                bar_f.configure(bg=PINK_HI if active else BG)
            if new_tab != 'Queue':
                if not search_f.winfo_manager():
                    search_f.pack(side='right')
            else:
                search_f.pack_forget()
            columns = ('Game', 'Version', 'Status', 'Duration' if new_tab != 'History' else 'Built')
            table.configure(columns=columns, selectmode='extended' if new_tab == 'Library' else 'browse')
            col_scale = row_h / 39.0
            for col, base_w in zip(columns, (210, 84, 128, 116 if new_tab == 'History' else 80)):
                hdr_w, _ = measure_text(win, col, (FONT, 9))
                width = max(int(round(base_w * col_scale)), int(math.ceil(hdr_w)) + 20)
                table.heading(col, text=col, anchor='w')
                table.column(col, width=width, minwidth=max(56, int(math.ceil(hdr_w)) + 16), stretch=col == 'Game', anchor='w')
            for wdg in footer.winfo_children(): wdg.destroy()
            btns.clear()
            rebuild_btn = None
            if new_tab == 'Queue':
                action('run', 'Pause after current' if self.running_queue else 'Run queue', run, True)
                action('up', 'Move up', lambda: move(-1))
                action('down', 'Move down', lambda: move(1))
                action('remove', 'Remove from queue', remove)
                action('clear', 'Clear Queue', clear_queue)
            else:
                action('load', 'Load in builder', open_game, True)
                action('add', 'Add to queue', add)
                if new_tab == 'Library':
                    rebuild_btn = action('rebuild', 'Rebuild Outdated', rebuild_outdated)
                    update_rebuild_btn()
                action('ipa', 'Show IPA', reveal)
                if new_tab == 'History': action('logs', 'Show logs', logs)
                action('clean', 'Clean build folder', clean_build)
                if new_tab == 'Library': action('forget', 'Forget', remove)
            win.rebuild_btn = rebuild_btn
            win.action_buttons = {k: b for k, (b, _) in btns.items()}
            update_scan_ui()
            redraw()
            sync_buttons()
            target = tabs[new_tab][0] if focus_target == 'tab' else table
            if win.winfo_ismapped():
                try:
                    target.focus_set()
                except tk.TclError:
                    pass
            else:
                win.set_initial_focus(target)
        table.bind('<<TreeviewSelect>>', lambda e=None: (details(e), sync_buttons()))
        table.bind('<Double-1>', open_game)
        table.bind('<Return>', open_game)
        query.trace_add('write', redraw_table)
        win.redraw = lambda *a: (redraw(*a), sync_buttons())
        win.sync_state = sync_buttons
        win.set_tab = set_tab
        win.update_scan_ui = update_scan_ui
        win.tabs = tabs
        win.table = table
        win.footer = footer
        win.body = body
        win.freshness_map = freshness_map
        win.rebuild_outdated = rebuild_outdated
        win.rebuild_btn = rebuild_btn
        set_tab(tab, focus_target='table')
        return win

    def _dialog(self, title, geometry, minsize=None, on_close=None):
        """Create a themed, accessible secondary dialog with dark title bar, sizing, and Escape dismissal."""
        return AccessibleDialog(self, title=title, geometry=geometry, minsize=minsize, bg=BG, on_close=on_close)

    def _cache(self):
        win = self._dialog('Build cache', '660x440', minsize=(480, 320))
        self._cache_win = win
        win.columnconfigure(0, weight=1)
        win.rowconfigure(2, weight=1)
        tk.Label(win, text='Build cache', bg=BG, fg=TEXT, font=(FONT_D, 17, 'bold'), anchor='w').grid(
            row=0, column=0, columnspan=2, sticky='w', padx=18, pady=(18, 4))
        cache_sub = tk.Label(win, text='Compiler caches, extracted files, converted NSPs, and staged copies. Original games, saves, tools, and IPAs stay in place.',
                             bg=BG, fg=MUTED, font=(FONT, 10), anchor='w', justify='left')
        cache_sub.grid(row=1, column=0, columnspan=2, sticky='ew', padx=18, pady=6)
        bind_responsive_text(cache_sub, mode='wrap', min_width=220, pad=36, container=win)
        choices = tk.Listbox(win, selectmode='extended', exportselection=False, bg=CARD, fg=TEXT,
                             selectbackground=PINK_DEEP, selectforeground=PINK_HI, font=(FONT, 11),
                             relief='flat', **focus_style(BORDER))
        sb = ttk.Scrollbar(win, orient='vertical', command=choices.yview, style='Dark.Vertical.TScrollbar')
        choices.configure(yscrollcommand=sb.set)
        choices.grid(row=2, column=0, sticky='nsew', padx=(18, 0), pady=10)
        sb.grid(row=2, column=1, sticky='ns', padx=(0, 18), pady=10)
        empty_lbl = tk.Label(choices, text='No cached compiler files found.\nBuild a game first to populate the cache.',
                             bg=CARD, fg=MUTED, font=(FONT, 10), justify='center')
        bind_responsive_text(empty_lbl, mode='wrap', min_width=160, pad=24, container=choices)
        info = tk.Label(win, bg=BG, fg=MUTED, font=(FONT, 10), anchor='w', justify='left')
        info.grid(row=3, column=0, columnspan=2, sticky='ew', padx=18)
        bind_wrap(win, info, pad=36)
        groups = []
        busy = False
        def selected_indices(): return [i for i in choices.curselection() if i < len(groups)]
        def selected(): return [p for i in selected_indices() for p in groups[i][0]]
        def selected_mb(): return sum(groups[i][1] for i in selected_indices())
        def group_size_mb(paths):
            total = 0
            for p in paths:
                try: total += p.stat().st_size
                except OSError: pass
            return total / 2**20
        def display(*_):
            if busy: return
            total_mb = sum(size_mb for _, size_mb in groups)
            info.configure(text=f'{total_mb:,.1f} MB total    ·    {selected_mb():,.1f} MB selected')
            if groups:
                empty_lbl.place_forget()
            else:
                empty_lbl.place(relx=0.5, rely=0.5, anchor='center')
        def populate():
            nonlocal busy
            if busy: return
            busy = True
            empty_lbl.place_forget()
            sync_cache()
            choices.delete(0, 'end'); groups.clear()
            info.configure(text='Scanning build cache…')
            games = list(self.library.games.values())
            def scan():
                found, err = [], None
                try:
                    for title, files in library.cache_groups(games):
                        if files:
                            found.append((title, files, group_size_mb(files)))
                except OSError as exc:
                    err = exc
                def apply():
                    nonlocal busy
                    if not win.winfo_exists(): return
                    busy = False
                    sync_cache()
                    choices.delete(0, 'end'); groups.clear()
                    for title, files, size_mb in found:
                        groups.append((files, size_mb))
                        choices.insert('end', f'  {title}    ·    {size_mb:,.1f} MB')
                    display()
                    if err is not None:
                        messagebox.showerror('Cache', str(err), parent=win)
                self.q.put(('cache', (win, apply)))
            threading.Thread(target=scan, daemon=True).start()
        def clear():
            nonlocal busy
            if busy: return
            files = selected()
            if self._is_busy():
                messagebox.showinfo('Busy', 'Wait until the current task finishes.', parent=win); return
            if files and messagebox.askyesno('Clear cache', f'Remove {selected_mb():,.1f} MB of build artifacts? Original game files and IPAs stay in place, but future builds may take longer.', parent=win):
                busy = True
                empty_lbl.place_forget()
                sync_cache()
                info.configure(text='Clearing selected cache files…')
                games = list(self.library.games.values())
                def remove():
                    err = None
                    try: library.clear_cache(games, files)
                    except OSError as exc: err = exc
                    def done():
                        nonlocal busy
                        if not win.winfo_exists(): return
                        busy = False
                        sync_cache()
                        if err is not None: messagebox.showerror('Cache', str(err), parent=win)
                        populate()
                    self.q.put(('cache', (win, done)))
                threading.Thread(target=remove, daemon=True).start()
        clear_btn = Ghost(win, 'Clear selected', clear, bg=BG)
        def sync_cache():
            if win.winfo_exists():
                clear_btn.set_enabled(not busy and not self._is_busy())
        win.sync_state = sync_cache
        choices.bind('<<ListboxSelect>>', display)
        clear_btn.grid(row=4, column=0, columnspan=2, sticky='e', padx=18, pady=12)
        sync_cache()
        win.set_initial_focus(choices)
        populate()
        return win

    def _catalog(self):
        if not self.files: return
        game = self.library.games.get(library.key(self.files)) or library.identify(self.files)
        tid = game.get('title_id', '')
        path = REPO / 'dm/games' / tid / 'achievements.tsv'
        if not re.fullmatch('[0-9A-Fa-f]{16}', tid) or not path.is_file():
            messagebox.showinfo('Achievements', 'No bundled catalog for this selection. Automatic achievement hooks can still run.'); return
        win = self._dialog(game['name'] + ' · Achievements', '640x480', minsize=(420, 300))
        box_f = tk.Frame(win, bg=BG); box_f.pack(fill='both', expand=True, padx=18, pady=18)
        box = tk.Text(box_f, bg=CARD, fg=TEXT, font=(FONT, 11), wrap='word', relief='flat', bd=0,
                      padx=18, pady=16, takefocus=1, **focus_style(BORDER))
        sb = ttk.Scrollbar(box_f, orient='vertical', command=box.yview, style='Dark.Vertical.TScrollbar')
        box.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        box.pack(side='left', fill='both', expand=True)
        box.tag_configure('title', foreground=PINK_HI, font=(FONT, 12, 'bold'))
        for row in path.read_text(encoding='utf-8').splitlines():
            if row.startswith(('#', 'id\t')): continue
            fields = row.split('\t')
            if len(fields) >= 3:
                box.insert('end', fields[1] + '\n', 'title')
                box.insert('end', fields[2] + '\n\n')
        box.configure(state='disabled')
        win.set_initial_focus(box)
        return win

    def _updates(self, automatic=False):
        if not automatic:
            self._open_updates()
        if self.checking or self.updating:
            self._render_updates_dialog()
            return self._updates_win if not automatic else None
        self.checking = True
        self._render_updates_dialog()
        def check():
            import updates
            try:
                result = updates.check()
            except Exception:
                result = updates.UpdateResult(
                    'error',
                    'Could not check for updates right now. Open the releases page to check manually.',
                    updates.RELEASES_URL,
                    '',
                )
            self.q.put(('updates', (automatic, result)))
        threading.Thread(target=check, daemon=True).start()
        return self._updates_win if not automatic else None

    def _open_updates(self):
        if self._updates_win and self._updates_win.winfo_exists():
            self._updates_win.lift()
            self._render_updates_dialog()
            return self._updates_win
        win = self._dialog('NXNative Updates', '540x330', minsize=(460, 290))
        self._updates_win = win

        top = tk.Frame(win, bg=BG); top.pack(fill='x', padx=18, pady=(16, 10))
        tk.Label(top, text='Windows Updates', bg=BG, fg=TEXT, font=(FONT_D, 14, 'bold')).pack(side='left')
        status_lbl = tk.Label(top, text='', bg=BG, fg=MUTED, font=(FONT, 9, 'bold'))
        status_lbl.pack(side='right', pady=(4, 0))

        card = Surface(win, pad=16, radius=14, fill=CARD, outline=BORDER, bg=BG)
        card.pack(fill='x', padx=18, pady=(0, 14))
        b = card.body
        tk.Label(b, text='Current build', bg=CARD, fg=MUTED, font=(FONT, 9), anchor='w').pack(fill='x')
        build_lbl = tk.Label(b, text='', bg=CARD, fg=TEXT, font=(FONT, 10, 'bold'), anchor='w')
        build_lbl.pack(fill='x', pady=(2, 10))
        tk.Frame(b, bg=BORDER, height=1).pack(fill='x', pady=(0, 10))
        msg_lbl = tk.Label(b, text='', bg=CARD, fg=TEXT, font=(FONT, 10), anchor='w', justify='left', wraplength=460)
        msg_lbl.pack(fill='x')
        b.bind('<Configure>', lambda e, m=msg_lbl: m.winfo_exists() and m.configure(wraplength=max(240, e.width)))

        actions = tk.Frame(win, bg=BG); actions.pack(fill='x', padx=18, pady=(0, 12))
        check_btn = Ghost(actions, 'Check now', lambda: self._updates(False), bg=BG, height=32)
        check_btn.pack(side='left')
        install_btn = Ghost(actions, 'Install update', self._prompt_self_update, bg=BG, height=32)
        open_btn = Ghost(actions, 'Open releases', self._open_update_url, bg=BG, height=32)
        Ghost(actions, 'Close', win.destroy, bg=BG, height=32).pack(side='right')

        automatic = tk.BooleanVar(win, self.s.get('check_updates', True))
        def toggle():
            self.s['check_updates'] = bool(automatic.get())
            save_settings(self.s)
        chk = tk.Checkbutton(win, text='Check the Windows fork for updates at startup', variable=automatic, command=toggle,
                             bg=BG, fg=TEXT, activebackground=BG, activeforeground=TEXT, selectcolor=FIELD,
                             font=(FONT, 10), **focus_style(BG))
        chk.pack(side='bottom', anchor='w', padx=18, pady=(0, 14))

        win.bind('<Escape>', lambda e: win.destroy())
        self._updates_ui = dict(
            card=card, status=status_lbl, build=build_lbl, message=msg_lbl,
            check_btn=check_btn, install_btn=install_btn, open_btn=open_btn, auto_var=automatic, auto_chk=chk,
        )
        self._render_updates_dialog()
        return win

    def _render_updates_dialog(self):
        win = self._updates_win
        ui = self._updates_ui
        if not win or not ui or not win.winfo_exists():
            return
        res = self.update_result
        if self.checking:
            status_text, status_color = 'Checking for updates…', MUTED
        elif res is None:
            status_text, status_color = 'Not checked yet', MUTED
        else:
            status_text, status_color = {
                'available': ('Update available', PINK_HI),
                'current': ('Up to date', OK),
                'unknown': ('Version unknown', MUTED),
                'error': ('Check failed', BAD),
            }.get(res.status, ('Updates', MUTED))
        ui['status'].configure(text=status_text, fg=status_color)
        ui['build'].configure(text=res.local if (res and res.local) else 'Detecting build…')
        if self.checking and res is None:
            msg_text, msg_color = 'Checking the Windows fork for updates…', MUTED
        elif res is not None:
            msg_text = res.message
            msg_color = BAD if res.status == 'error' else TEXT
        else:
            msg_text, msg_color = 'Click Check now to check the Windows fork for updates.', MUTED
        ui['message'].configure(text=msg_text, fg=msg_color)
        ui['check_btn'].set_enabled(not self.checking and not self.updating)
        info = self._last_update or (getattr(res, 'info', None) if res else None)
        can_install = bool(info and info.update_available and info.can_self_update and not self.checking)
        if can_install:
            if not ui['install_btn'].winfo_manager():
                ui['install_btn'].pack(side='left', padx=(10, 0))
            ui['install_btn'].set_enabled(not self._is_busy())
        elif ui['install_btn'].winfo_manager():
            ui['install_btn'].pack_forget()
        url = res.url if res else ''
        if url:
            if not ui['open_btn'].winfo_manager():
                ui['open_btn'].pack(side='left', padx=(10, 0))
        else:
            if ui['open_btn'].winfo_manager():
                ui['open_btn'].pack_forget()
        if ui['card'].winfo_exists():
            ui['card']._fit()

    def _open_update_url(self):
        url = self.update_result.url if self.update_result else ''
        if url:
            self._open_url(url)

    def _prompt_self_update(self):
        info = self._last_update or (getattr(self.update_result, 'info', None) if self.update_result else None)
        if not info or not info.can_self_update:
            return
        if self._is_busy():
            messagebox.showinfo('Busy', 'Wait until the current build, queue, or setup task finishes before installing an update.')
            return
        prompt = (
            f'{info.message}\n\n'
            'Download, verify SHA-256, replace this packaged install after exit, and relaunch NXNative Windows?\n\n'
            'Your SDK and settings in %LOCALAPPDATA%\\NXNative will be preserved.'
        )
        if messagebox.askyesno('Install Windows update', prompt):
            self._start_self_update(info)

    def _update_result(self, automatic, result):
        import updates
        self.checking = False
        if isinstance(result, updates.UpdateInfo):
            info = result
            self._last_update = info
            st = 'available' if info.update_available else ('error' if info.kind == 'error' else ('unknown' if info.kind == 'unknown' else 'current'))
            self.update_result = updates.UpdateResult(st, info.message, info.web_url, updates.describe_local(info.installed), info=info)
            if info.update_available:
                self.update_link.configure(text='Update available')
                self.update_link.set_color(PINK_HI)
            else:
                self.update_link.configure(text='Updates')
                self.update_link.set_color(MUTED)
            self._render_updates_dialog()
            if automatic:
                return
            has_action = bool(info.update_available or (info.kind == 'unknown' and info.web_url))
            if not info.update_available:
                if has_action and info.web_url and messagebox.askyesno('Windows updates', info.message + '\n\nOpen the fork in your browser?'):
                    self._open_url(info.web_url)
                else:
                    messagebox.showinfo('Windows updates', info.message)
                return
            if info.can_self_update:
                if self._is_busy():
                    messagebox.showinfo('Busy', 'Wait until the current build, queue, or setup task finishes before installing an update.')
                    return
                prompt = (
                    f'{info.message}\n\n'
                    'Download, verify SHA-256, replace this packaged install after exit, and relaunch NXNative Windows?\n\n'
                    'Your SDK and settings in %LOCALAPPDATA%\\NXNative will be preserved.'
                )
                if messagebox.askyesno('Install Windows update', prompt):
                    self._start_self_update(info)
                return
            reason = f'\n\n{info.self_update_reason}' if info.self_update_reason else ''
            if info.web_url and messagebox.askyesno('Windows updates', info.message + reason + '\n\nOpen the fork in your browser?'):
                self._open_url(info.web_url)
            elif not info.web_url:
                messagebox.showinfo('Windows updates', info.message + reason)
            return
        self.update_result = result
        self._last_update = getattr(result, 'info', None)
        if result.status == 'available':
            self.update_link.configure(text='Update available')
            self.update_link.set_color(PINK_HI)
        else:
            self.update_link.configure(text='Updates')
            self.update_link.set_color(MUTED)
        self._render_updates_dialog()

    def _start_self_update(self, info):
        if self._is_busy():
            messagebox.showinfo('Busy', 'Wait until the current build, queue, or setup task finishes before installing an update.')
            return
        self.updating = True
        self._sync_controls()
        self._pill(f'Updating to {info.latest}…', MUTED)
        if not self.details: self._toggle_details()
        self._write(f'\nStarting verified update to {info.latest}…\n', 'pink')
        self.after_idle(lambda: self._canvas.yview_moveto(1))

        def worker():
            import tempfile, updates
            work_dir = Path(tempfile.mkdtemp(prefix='.nxnative-dl-', dir=REPO.parent))
            staged_dir = None
            try:
                last_pct = [-1]
                def on_progress(done, total):
                    if total and total > 0:
                        pct = int(done * 100 / total)
                        if pct != last_pct[0] and (pct == 100 or pct - last_pct[0] >= 5):
                            last_pct[0] = pct
                            self.q.put(('update_progress', f'Downloading {info.zip_name} ({pct}%)…'))
                self.q.put(('update_progress', f'Downloading {info.zip_name} and SHA-256 checksum…'))
                zip_path = updates.download_and_verify(info, work_dir, progress=on_progress)
                self.q.put(('line', f'SHA-256 verified for {zip_path.name}.'))
                self.q.put(('update_progress', f'Staging {info.latest}…'))
                staged_dir = updates.stage_archive(zip_path, info.latest, install_root=REPO)
                self.q.put(('update_progress', 'Preserving user toolchain and SDK settings…'))
                migrated = updates.migrate_user_files(REPO)
                if migrated:
                    self.q.put(('line', f'Migrated {len(migrated)} user item(s) to persistent %LOCALAPPDATA%\\NXNative.'))
                self.q.put(('update_staged', (info, staged_dir, work_dir)))
            except Exception as exc:
                shutil.rmtree(work_dir, ignore_errors=True)
                if staged_dir is not None:
                    shutil.rmtree(staged_dir, ignore_errors=True)
                self.q.put(('update_error', str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_self_update(self, info, staged_dir, work_dir):
        import updates
        error_log = STATE / 'update-error.log'
        try:
            updates.launch_swap_helper(
                target=REPO,
                staged=staged_dir,
                pid=os.getpid(),
                relaunch=True,
                cleanup_paths=[work_dir],
                python_exe=console_python(),
                error_log=error_log,
            )
        except Exception as exc:
            shutil.rmtree(work_dir, ignore_errors=True)
            shutil.rmtree(staged_dir, ignore_errors=True)
            self._update_error(f'Could not launch the update swap helper: {exc}')
            return
        self._write(f'Update {info.latest} staged. Closing to apply update and relaunch…\n', 'ok')
        self._save_prefs()
        self.updating = False
        self.destroy()

    def _update_error(self, msg):
        self.updating = False
        self._sync_controls()
        self._write(f'[RED] Update failed: {msg}\n', 'red')
        self._recheck_doctor()
        messagebox.showerror('Update failed', msg)

    def _open_url(self, url):
        webbrowser.open(url)

    def _open_settings(self):
        if self._settings_win and self._settings_win.winfo_exists():
            self._settings_win.lift(); return self._settings_win
        win = self._dialog('NXNative Settings', '460x180')
        win.resizable(False, False)
        self._settings_win = win
        tk.Label(win, text='Settings', bg=BG, fg=TEXT, font=(FONT_D, 14, 'bold')).pack(anchor='w', padx=18, pady=(16, 10))
        automatic = tk.BooleanVar(win, self.s.get('check_updates', True))
        def toggle():
            self.s['check_updates'] = bool(automatic.get())
            save_settings(self.s)
        cb = tk.Checkbutton(win, text='Check the Windows fork for updates at startup', variable=automatic, command=toggle,
                            bg=BG, fg=TEXT, activebackground=BG, activeforeground=TEXT, selectcolor=FIELD,
                            font=(FONT, 10), **focus_style(BG))
        cb.pack(anchor='w', padx=18, pady=(4, 14))
        win._check_updates_var = automatic
        win._check_updates_cb = cb
        Ghost(win, 'Close', win.destroy, bg=BG, height=30).pack(anchor='e', padx=18, pady=(0, 14))
        win.bind('<Escape>', lambda e: win.destroy())
        return win

    def _setup(self):
        if self._is_busy(): return
        if not messagebox.askyesno('Set up Windows tools',
                'Install missing Python packages, .NET 10, LLVM, Vulkan SDK, Zstandard and the local ARM32 compiler?\n\n'
                'WinGet package and source agreements will be accepted. Apple downloads are separate.',
                parent=self._doctor_win): return
        self._maintenance([console_python(), '-u', str(REPO / 'scripts/setup_windows.py'), '--apply', '--arm32', '--progress', 'json'],
                          label='Setting up tools…', kind='setup')

    def _maintenance(self, cmd, label='Setting up tools…', kind='setup'):
        if self._is_busy(): return
        self.maintenance = True
        self.maint_cancelled = False
        self.maint_proc = None
        self.maint_kind = kind
        self.n = 1
        self._pill(label, MUTED)
        self.btn.set('indeterminate', label, 0.0)
        self.status.configure(text='', fg=MUTED)
        self._show_cancel_controls(False)
        if self._doctor_win and self._doctor_win.winfo_exists(): self._doctor_win.close()
        self._sync_controls()
        if not self.details: self._toggle_details()
        self.after_idle(lambda: self._canvas.yview_moveto(1))
        def task():
            popen_kw = {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)} if os.name == 'nt' else {'start_new_session': True}
            try:
                env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
                with subprocess.Popen(cmd, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, encoding='utf-8', errors='replace', bufsize=1, env=env, **popen_kw) as p:
                    self.maint_proc = p
                    if self.maint_cancelled:
                        self._terminate_process(p)
                    for line in p.stdout:
                        line = line.rstrip('\n')
                        try: ev = json.loads(line) if line.startswith('{') else None
                        except ValueError: ev = None
                        self.q.put(('ev', ev) if isinstance(ev, dict) else ('line', line))
                    rc = p.wait()
            except OSError as exc:
                self.q.put(('line', str(exc))); rc = 1
            self.q.put(('maintenance', rc))
        threading.Thread(target=task, daemon=True).start()

    # ---- toolchain ----
    def _missing_required_tools(self):
        return [r for r in self.doctor_results if r.get('required', True) and not r.get('ok')]

    def _open_url(self, url):
        if url:
            webbrowser.open(url)

    def _doctor(self):
        result = None
        try:
            import doctor, toolchain as tc
            try:
                result = doctor.checks()
            except tc.ToolchainConfigError as e:
                result = [{
                    'name': 'toolchain.json',
                    'label': 'Toolchain configuration (win/toolchain.json)',
                    'ok': False,
                    'detail': str(e),
                    'how': str(e),
                    'gui_how': 'Fix the syntax error in win/toolchain.json (escape backslashes as \\\\ or use forward slashes /), then click "Re-check".',
                    'required': True,
                }]
        except BaseException as e:
            if isinstance(e, KeyboardInterrupt):
                raise
            result = [{
                'name': 'Toolchain check',
                'label': 'Toolchain check',
                'ok': False,
                'detail': str(e) or type(e).__name__,
                'how': '',
                'gui_how': 'Click "Re-check" to try again.',
                'required': True,
            }]
        finally:
            if result is None:
                result = [{
                    'name': 'Toolchain check',
                    'label': 'Toolchain check',
                    'ok': False,
                    'detail': 'Toolchain check stopped unexpectedly.',
                    'how': '',
                    'gui_how': 'Click "Re-check" to try again.',
                    'required': True,
                }]
            self.q.put(('doctor', result))

    def _recheck_doctor(self):
        self._pill('Checking tools…', FAINT)
        threading.Thread(target=self._doctor, daemon=True).start()

    def _open_doctor(self):
        if self._doctor_win and self._doctor_win.winfo_exists():
            self._doctor_win.lift(); self._render_doctor_dialog(); self._sync_controls()
            if self._doctor_canvas and self._doctor_canvas.winfo_exists():
                self._doctor_win.set_initial_focus(self._doctor_canvas)
            return self._doctor_win
        import toolchain as tc
        def _clear_doctor():
            self._doctor_win = None
            self._doctor_box = None
            self._doctor_canvas = None
            self._doctor_list = None
            self._doctor_summary = None
        win = AccessibleDialog(
            self, title='NXNative Toolchain Check', geometry='840x680', minsize=(720, 520), bg=BG,
            on_close=_clear_doctor,
        )
        self._doctor_win = win
        top = tk.Frame(win, bg=BG); top.pack(fill='x', padx=18, pady=(16, 10))
        btns = tk.Frame(top, bg=BG); btns.pack(side='right')
        title_box = tk.Frame(top, bg=BG); title_box.pack(side='left', fill='x', expand=True, padx=(0, 12))
        doc_title = tk.Label(title_box, text='Toolchain & Dependencies', bg=BG, fg=TEXT, font=(FONT_D, 14, 'bold'), anchor='w', justify='left')
        doc_title.pack(fill='x')
        bind_wrap(title_box, doc_title, pad=4, min_width=140)
        self._doctor_summary = tk.Label(title_box, text='Checking toolchain…', bg=BG, fg=MUTED, font=(FONT, 9), anchor='w', justify='left')
        self._doctor_summary.pack(fill='x', pady=(2, 0))
        bind_wrap(title_box, self._doctor_summary, pad=4, min_width=140)
        self._doctor_install_btn = None
        if os.name == 'nt':
            self._doctor_install_btn = Ghost(btns, 'Install missing', self._setup, bg=BG)
            self._doctor_install_btn.pack(side='left', padx=(0, 8))
        self._doctor_xip_btn = Ghost(btns, 'Extract Xcode.xip…', self._extract_xip, bg=BG)
        self._doctor_xip_btn.pack(side='left', padx=(0, 8))
        Ghost(btns, 'Re-check', self._recheck_doctor, bg=BG).pack(side='left')

        # Persistent tool path overrides (saved to %LOCALAPPDATA%\NXNative\toolchain.json)
        paths_card = tk.Frame(win, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        paths_card.pack(fill='x', padx=18, pady=(0, 12))
        paths_hdr = tk.Frame(paths_card, bg=CARD); paths_hdr.pack(fill='x', padx=14, pady=(10, 6))
        tk.Label(paths_hdr, text='Tool paths', bg=CARD, fg=TEXT, font=(FONT, 10, 'bold')).pack(side='left')
        cfg_path = tc.user_config_path()
        tk.Label(paths_hdr, text=f'Saved to {cfg_path}', bg=CARD, fg=MUTED, font=(FONT, 8)).pack(side='right')

        try:
            current_cfg = tc._cfg()
        except tc.ToolchainConfigError:
            current_cfg = {}
        path_specs = (
            ('ios_sdk', 'iPhoneOS SDK', 'Choose iPhoneOS*.sdk folder'),
            ('metal_tools', 'Metal Developer Tools', 'Choose Metal Developer Tools folder'),
            ('llvm', 'LLVM folder', 'Choose LLVM install folder'),
            ('spirv_cross_dir', 'SPIRV-Cross folder', 'Choose folder containing spirv-cross'),
            ('zstd_dir', 'Zstandard folder', 'Choose folder containing zstd'),
        )
        path_vars = {}
        self._doctor_path_vars = path_vars
        for key, label, dialog_title in path_specs:
            row = tk.Frame(paths_card, bg=CARD); row.pack(fill='x', padx=14, pady=3)
            tk.Label(row, text=label, width=20, anchor='w', bg=CARD, fg=TEXT, font=(FONT, 9)).pack(side='left')
            var = tk.StringVar(win, value=str(current_cfg.get(key) or ''))
            path_vars[key] = var
            ent = tk.Entry(row, textvariable=var, bg=FIELD, fg=TEXT, insertbackground=PINK, relief='flat',
                           font=(MONO, 9), **focus_style(BORDER))
            ent.pack(side='left', fill='x', expand=True, padx=(4, 8), ipady=3)
            def _browse(v=var, title=dialog_title):
                initial = v.get().strip() or str(tc.default_sdk_dir())
                if not Path(initial).exists():
                    initial = str(Path.home())
                picked = filedialog.askdirectory(title=title, initialdir=initial, parent=win)
                if picked:
                    v.set(picked)
            Ghost(row, 'Browse…', _browse, bg=CARD, height=26).pack(side='left', padx=(0, 4))
            Ghost(row, 'Clear', lambda v=var: v.set(''), bg=CARD, height=26).pack(side='left')

        paths_foot = tk.Frame(paths_card, bg=CARD); paths_foot.pack(fill='x', padx=14, pady=(6, 10))
        paths_status = tk.Label(paths_foot, text='Leave blank to auto-detect from %LOCALAPPDATA%\\NXNative\\sdk and standard install locations.',
                                bg=CARD, fg=MUTED, font=(FONT, 8), anchor='w')
        paths_status.pack(side='left', fill='x', expand=True)
        def _save_paths():
            try:
                data = tc.load_user_config()
            except tc.ToolchainConfigError:
                data = {}
            for key, var in path_vars.items():
                val = var.get().strip()
                if val:
                    data[key] = val
                else:
                    data.pop(key, None)
            try:
                saved = tc.save_user_config(data)
            except OSError as exc:
                messagebox.showerror('Save paths', str(exc), parent=win)
                return
            paths_status.configure(text=f'Saved to {saved}', fg=OK)
            self._recheck_doctor()
        self._doctor_save_paths = _save_paths
        tk.Button(paths_foot, text='Save paths', command=_save_paths, bg=PINK_LO, activebackground=PINK_ACT,
                  activeforeground=TEXT, fg=TEXT, font=(FONT, 9, 'bold'), relief='flat', borderwidth=0,
                  padx=14, pady=4, cursor='hand2', **focus_style(CARD)).pack(side='right')

        box_f = tk.Frame(win, bg=BG); box_f.pack(fill='both', expand=True, padx=18, pady=(0, 12))
        canvas = tk.Canvas(box_f, bg=BG, highlightthickness=0, bd=0, takefocus=1)
        sb = ttk.Scrollbar(box_f, orient='vertical', command=canvas.yview, style='Dark.Vertical.TScrollbar')
        canvas.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        canvas.pack(side='left', fill='both', expand=True)
        rows_frame = tk.Frame(canvas, bg=BG)
        canvas_win = canvas.create_window((0, 0), window=rows_frame, anchor='nw')

        def _sync_doctor_scroll(e=None):
            if not canvas.winfo_exists(): return
            canvas.update_idletasks()
            bbox = canvas.bbox('all')
            if bbox: canvas.configure(scrollregion=bbox)

        def _on_doctor_cfg(e):
            canvas.itemconfigure(canvas_win, width=max(1, e.width))
            _sync_doctor_scroll()

        def _on_doctor_wheel(e):
            if not canvas.winfo_exists() or canvas.yview() == (0.0, 1.0): return
            delta = -1 * int(e.delta / 120) if e.delta else 0
            if delta: canvas.yview_scroll(delta, 'units')

        canvas.bind('<Configure>', _on_doctor_cfg)
        rows_frame.bind('<Configure>', _sync_doctor_scroll)
        win.bind('<MouseWheel>', _on_doctor_wheel)
        win.bind('<Button-4>', lambda e: canvas.winfo_exists() and canvas.yview() != (0.0, 1.0) and canvas.yview_scroll(-1, 'units'))
        win.bind('<Button-5>', lambda e: canvas.winfo_exists() and canvas.yview() != (0.0, 1.0) and canvas.yview_scroll(1, 'units'))
        self._doctor_canvas = canvas
        self._doctor_list = rows_frame
        self._render_doctor_dialog()
        self._sync_controls()
        win.set_initial_focus(canvas)
        return win

    def _insert_linked_text(self, t, text, default_tag='dim', start_idx=0):
        pos = 0
        idx = start_idx
        for m in URL_RE.finditer(text):
            raw = m.group(0)
            url = raw.rstrip('.,;:')
            end = m.start() + len(url)
            if m.start() > pos:
                t.insert('end', text[pos:m.start()], default_tag)
            tag = f'url_{idx}'
            idx += 1
            t.insert('end', url, ('link', tag))
            t.tag_bind(tag, '<Button-1>', lambda e, u=url: self._open_url(u))
            pos = end
        if pos < len(text):
            t.insert('end', text[pos:], default_tag)
        return idx

    def _render_doctor_dialog(self):
        if getattr(self, '_doctor_box', None) and self._doctor_box.winfo_exists():
            t = self._doctor_box
            t.configure(state='normal'); t.delete('1.0', 'end')
            if hasattr(t, 'tag_names'):
                for tag in t.tag_names():
                    if tag.startswith('url_'): t.tag_delete(tag)
            if not self.doctor_results:
                t.insert('end', 'Checking toolchain…\n', 'dim')
            else:
                url_idx = 0
                for r in self.doctor_results:
                    ok = r.get('ok')
                    req = r.get('required', True)
                    manual = r.get('manual', False)
                    if ok: mark, tag = '[ok ]', 'ok'
                    elif req and manual: mark, tag = '[APPLE]', 'manual'
                    elif req: mark, tag = '[MISS]', 'bad'
                    else: mark, tag = '[opt ]', 'opt'
                    t.insert('end', f'{mark} ', tag)
                    t.insert('end', r.get('label') or r.get('name', ''), 'head')
                    if not ok and req and manual: t.insert('end', ' (manual Apple download)', 'manual')
                    if r.get('detail'): t.insert('end', f': {r["detail"]}', 'dim')
                    t.insert('end', '\n')
                    guidance = r.get('gui_how') or r.get('how', '')
                    if not ok and guidance:
                        t.insert('end', '       → ', 'dim')
                        if hasattr(self, '_insert_linked_text'):
                            url_idx = self._insert_linked_text(t, guidance, 'dim', url_idx)
                        else:
                            t.insert('end', guidance, 'dim')
                        t.insert('end', '\n', 'dim')
            t.configure(state='disabled')
        if not getattr(self, '_doctor_list', None) or not self._doctor_list.winfo_exists(): return
        container = self._doctor_list
        for wdg in container.winfo_children(): wdg.destroy()
        if not self.doctor_results:
            if self._doctor_summary and self._doctor_summary.winfo_exists():
                self._doctor_summary.configure(text='Checking toolchain…', fg=MUTED)
            tk.Label(container, text='Checking toolchain…', bg=BG, fg=MUTED, font=(FONT, 10), anchor='w').pack(fill='x', pady=8)
            return

        missing_req = [r for r in self.doctor_results if r.get('required', True) and not r.get('ok')]
        missing_opt = [r for r in self.doctor_results if not r.get('required', True) and not r.get('ok')]
        if self._doctor_summary and self._doctor_summary.winfo_exists():
            if missing_req:
                n = len(missing_req)
                self._doctor_summary.configure(text=f'{n} required tool{"s" if n != 1 else ""} missing — install them before building.', fg=BAD)
            elif missing_opt:
                n = len(missing_opt)
                self._doctor_summary.configure(text=f'All required tools ready · {n} optional tool{"s" if n != 1 else ""} not installed.', fg=OK)
            else:
                self._doctor_summary.configure(text='All required and optional tools are ready.', fg=OK)

        ordered = sorted(self.doctor_results, key=lambda r: (bool(r.get('ok')), not r.get('required', True)))
        for r in ordered:
            ok = bool(r.get('ok'))
            req = r.get('required', True)
            manual = bool(r.get('manual', False))
            row_bg = CARD if ok else (ERR_BG if req else FIELD)
            row_outline = BORDER if ok else (ERR_OUTLINE if req else BORDER)
            card = Surface(container, pad=12, radius=12, fill=row_bg, outline=row_outline, bg=BG)
            card.pack(fill='x', pady=(0, 8))
            rb = card.body; rb.configure(bg=row_bg)

            if ok:
                Badge(rb, '✓', bg=row_bg, size=34, fill=RES_BG, fg=OK).pack(side='left', anchor='n')
                status_text, status_color = 'Ready', OK
            elif req and manual:
                Badge(rb, '!', bg=row_bg, size=34, fill=PINK_DEEP, fg=PINK_HI).pack(side='left', anchor='n')
                status_text, status_color = 'Required — manual Apple download', PINK_HI
            elif req:
                Badge(rb, '!', bg=row_bg, size=34, fill=PINK_DEEP, fg=BAD).pack(side='left', anchor='n')
                status_text, status_color = 'Required — missing', BAD
            else:
                Badge(rb, 'OPT', bg=row_bg, size=34, fill=FIELD_HI, fg=MUTED).pack(side='left', anchor='n')
                status_text, status_color = 'Optional — not installed', MUTED

            guidance = r.get('gui_how') or r.get('how', '')
            url = r.get('url', '')
            if not url and guidance:
                m_url = URL_RE.search(guidance)
                if m_url:
                    url = m_url.group(0).rstrip('.,;:')

            act = tk.Frame(rb, bg=row_bg)
            has_actions = False
            if not ok:
                kind = r.get('action_kind', '')
                if kind == 'extract_xip':
                    Ghost(act, 'Extract Xcode.xip…', self._extract_xip, bg=row_bg, height=30).pack(side='top', anchor='e')
                    if url:
                        Link(act, 'Download', lambda u=url: self._open_url(u), bg=row_bg, color=PINK).pack(side='top', anchor='e', pady=(4, 0))
                    has_actions = True
                elif kind == 'setup':
                    if os.name == 'nt':
                        Ghost(act, 'Install', self._setup, bg=row_bg, height=30).pack(side='top', anchor='e')
                        if url:
                            Link(act, 'Download', lambda u=url: self._open_url(u), bg=row_bg, color=MUTED).pack(side='top', anchor='e', pady=(4, 0))
                        has_actions = True
                    elif url:
                        Ghost(act, 'Download', lambda u=url: self._open_url(u), bg=row_bg, height=30).pack(side='top', anchor='e')
                        has_actions = True
                elif url:
                    Ghost(act, 'Download', lambda u=url: self._open_url(u), bg=row_bg, height=30).pack(side='top', anchor='e')
                    has_actions = True
            if has_actions:
                act.pack(side='right', anchor='n', padx=(12, 0))

            info = tk.Frame(rb, bg=row_bg)
            info.pack(side='left', fill='x', expand=True, padx=(12, 0))
            head = tk.Frame(info, bg=row_bg); head.pack(fill='x')
            tk.Label(head, text=r.get('label') or r.get('name', ''), bg=row_bg, fg=TEXT, font=(FONT, 10, 'bold'), anchor='w').pack(side='left')
            tk.Label(head, text=status_text, bg=row_bg, fg=status_color, font=(FONT, 9, 'bold'), anchor='w').pack(side='left', padx=(10, 0))

            wrap_labels = []
            if r.get('detail'):
                dl = tk.Label(info, text=r['detail'], bg=row_bg, fg=MUTED, font=(FONT, 9), anchor='w', justify='left', wraplength=480)
                dl.pack(fill='x', pady=(2, 0))
                wrap_labels.append(dl)
            if not ok and guidance:
                hl = tk.Label(info, text=guidance, bg=row_bg, fg=FAINT, font=(FONT, 9), anchor='w', justify='left', wraplength=480)
                hl.pack(fill='x', pady=(3, 0))
                wrap_labels.append(hl)
            if wrap_labels:
                info.bind('<Configure>', lambda e, ls=wrap_labels: [lbl.configure(wraplength=max(180, e.width)) for lbl in ls])

        def _fit_doctor():
            if not container.winfo_exists(): return
            Surface.fit_all(container)
            if self._doctor_canvas and self._doctor_canvas.winfo_exists():
                self._doctor_canvas.update_idletasks()
                bbox = self._doctor_canvas.bbox('all')
                if bbox: self._doctor_canvas.configure(scrollregion=bbox)

        self.after_idle(_fit_doctor)

    def _extract_xip(self):
        if self._is_busy():
            return
        xip = filedialog.askopenfilename(title='Choose Xcode_*.xip', initialdir=self._initial(), filetypes=[('Xcode XIP archive', '*.xip'), ('All files', '*.*')])
        if not xip or self._is_busy(): return
        if not self.details: self._toggle_details()
        self._write(f'\nExtracting iPhoneOS.sdk from {xip}…\n', 'pink')
        cmd = [console_python(), '-u', str(WIN / 'sdk/extract_xip.py'), xip, '--progress', 'json']
        self._maintenance(cmd, label='Extracting Xcode.xip…', kind='xip')

    # ---- build ----
    def _save_prefs(self):
        self.s.update(
            files=self.files, keys=self.keys,
            split=self.split, iml=self.iml, out=self.out,
            achievements=self.achievements_var.get(), mods_enabled=self.mods_enabled_var.get(),
            app_name=self.app_name_var.get().strip(),
            lang=self.lang_var.get(),
            bundle_id=self.bundle_id_var.get().strip(),
            show_fps=bool(self.show_fps_var.get()),
            icon=self.icon_var.get().strip(),
            mods_dir=self.mods_var.get().strip(),
            mods_selected=copy.deepcopy(self.mods_selected),
            mods_order=copy.deepcopy(self.mods_order),
            pso_ios_min=self.pso_min_var.get(),
            scan_folders=list(self.scan_folders),
            build_root=self.build_root_var.get().strip(),
            work_dir=self.work_dir_var.get().strip(),
            shader_files=bool(self.shader_files_var.get()),
            msl_external=bool(self.msl_external_var.get()),
            aoc_dir=self.aoc_dir_var.get().strip(),
            program=self.program_var.get().strip(),
            package=self.package_var.get().strip(),
            delete_extracted=bool(self.delete_extracted_var.get()),
        )
        save_settings(self.s)

    def _start(self, queued=False):
        if self.maintenance or self.updating or self.proc or self.staging or self.cleaning or (self.running_queue and not queued): return
        missing = self._missing_required_tools()
        if missing:
            n = len(missing)
            self.status.configure(text=f'{n} required tool{"s" if n != 1 else ""} missing — install them before building.', fg=BAD)
            self._open_doctor()
            return False
        is_folder_input = len(self.files) == 1 and Path(self.files[0]).is_dir()
        if not self.files:
            messagebox.showwarning('Game files', 'A game file is missing. Check the selection.'); return False
        if is_folder_input:
            if not library.is_game_folder(self.files[0]):
                messagebox.showwarning('Game files', 'The selected folder is not a valid extracted dump or build folder.'); return False
        try:
            library.preflight_build_storage(self.files, out=self.out, split=self.split)
        except FileNotFoundError:
            messagebox.showwarning('Game files', 'A game file is missing. Check the selection.'); return False
        except (OSError, ValueError) as exc:
            messagebox.showerror('Disk space / drive check', str(exc)); return False
        if not is_folder_input and any(not Path(f).is_file() for f in self.files):
            messagebox.showwarning('Game files', 'A game file is missing. Check the selection.'); return False
        is_nup = bool(self.files) and all(Path(f).suffix.lower() == '.nup' for f in self.files)
        needs_keys = library.requires_keys(self.files)
        if needs_keys and not Path(self.keys).is_file():
            messagebox.showwarning('prod.keys', 'Choose your prod.keys file before starting.'); return
        err = validate_launch_options(
            is_nup=is_nup,
            build_root=self.build_root_var.get(),
            work_dir=self.work_dir_var.get(),
            aoc_dir=self.aoc_dir_var.get(),
            program=self.program_var.get(),
        )
        if err:
            messagebox.showwarning(err[0], err[1]); return
        self._save_prefs()
        try:
            game = library.selection(self.files, self.s)
            if not queued: self.library.remember(game)
            elif game['id'] in self.library.games:
                # Preserve the resolved title and work folder when resuming an existing build.
                prior = self.library.games[game['id']]
                for field in ('name', 'title_id', 'build', 'cover', 'version'):
                    if prior.get(field): game[field] = prior[field]
        except (ValueError, OSError) as exc:
            messagebox.showerror('Game files', str(exc)); return
        if self.icon_var.get().strip() and not Path(self.icon_var.get().strip()).is_file():
            messagebox.showwarning('Custom icon', 'The selected icon file does not exist.'); return
        if self.mods_enabled_var.get() and self.mods_var.get().strip() and not Path(self.mods_var.get().strip()).is_dir():
            messagebox.showwarning('Mods', 'Choose an existing mods folder or disable mods.'); return
        snap = dict(
            game=game,
            queued=queued,
            files=list(self.files),
            keys=self.keys,
            is_nup=is_nup,
            needs_keys=needs_keys,
            out=self.out,
            split=self.split,
            iml=self.iml,
            app_name=self.app_name_var.get(),
            lang=self.lang_var.get(),
            bundle_id=self.bundle_id_var.get(),
            show_fps=bool(self.show_fps_var.get()),
            icon=self.icon_var.get(),
            mods_enabled=bool(self.mods_enabled_var.get()),
            mods_active=self._active_mods_dir(),
            mods_selected=copy.deepcopy(self.mods_selected),
            pso_ios_min=self.pso_min_var.get(),
            build_root=self.build_root_var.get(),
            work_dir=self.work_dir_var.get(),
            shader_files=bool(self.shader_files_var.get()),
            msl_external=bool(self.msl_external_var.get()),
            aoc_dir=self.aoc_dir_var.get(),
            program=self.program_var.get(),
            package=self.package_var.get(),
            clean_obj=bool(self.clean_obj_var.get()),
            delete_extracted=bool(self.delete_extracted_var.get()),
            achievements=bool(self.achievements_var.get()),
        )
        if (is_nup or is_folder_input) and len(self.files) == 1:
            return self._launch_build(snap, Path(snap['files'][0]), None)
        self.staging, self.cancelled, self.stop_queue_on_cancel = True, False, False
        self.current, self.stages, self.queued_job, self.current_stage = game, [], queued, ''
        self._hide_cards()
        self.tools_link.pack_forget()
        self._clear_log()
        self._queue_label()
        self.btn.set('running', 'Staging game files…', 0.0)
        self.status.configure(text='Preparing build folder…', fg=MUTED)
        self._show_cancel_controls(queued)
        self._sync_controls()
        def stage():
            try: folder, copied = library.stage_folder(snap['files'])
            except (OSError, ValueError) as exc: self.q.put(('staged', (snap, None, None, exc)))
            else: self.q.put(('staged', (snap, folder, copied, None)))
        threading.Thread(target=stage, daemon=True).start()
        return True

    def _launch_build(self, snap, folder, copied):
        mods = (snap['mods_active'] or next((d for d in (Path(folder) / 'mods', Path(snap['files'][0]).parent / 'mods') if d.is_dir()), None)) if snap['mods_enabled'] else None
        mods_selected = snap.get('mods_selected') if mods else None
        cmd = build_cli_args(
            folder, keys=snap['keys'], is_nup=snap['is_nup'], needs_keys=snap['needs_keys'],
            out=snap['out'], split=snap['split'], iml=snap['iml'],
            app_name=snap['app_name'], lang=snap['lang'], bundle_id=snap['bundle_id'],
            show_fps=snap['show_fps'], icon=snap['icon'],
            mods_dir=str(mods) if mods else '', pso_ios_min=snap['pso_ios_min'],
            build_root=snap['build_root'], work_dir=snap['work_dir'],
            shader_files=snap['shader_files'], aoc_dir=snap['aoc_dir'],
            program=snap['program'], package=snap['package'],
            clean_obj=snap['clean_obj'], mods_selected=mods_selected,
            delete_extracted=snap.get('delete_extracted', False),
        )
        self.clean_obj_var.set(False)
        self._clear_log()
        self._write(f'Game input  {folder}\n', 'dim')
        if copied: self._write(f'Copied (another drive, no hard link possible): {", ".join(copied)}\n', 'dim')
        self.out_ipa, self.cap_info, self.started, self.warn, self.mod_report = None, None, time.time(), [], None
        self.red_errors, self.generic_errors = [], []
        self.active_stage, self.build_folder = '', str(folder)
        self.err_logs_dir, self._last_failure = None, None
        self.out_romfs, self.out_romfs_size = None, None
        self.build_split, self.build_iml = bool(snap['split']), bool(snap['iml'])
        env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
        env['NXW_MODS_ENABLED'] = '1' if snap['mods_enabled'] else '0'
        env['NXW_ACHIEVEMENTS'] = '1' if snap['achievements'] else '0'
        env['DM_MSL_EXTERNAL'] = '1' if snap['msl_external'] else '0'
        if mods:
            env['NXW_MODS_DIR'] = str(mods)
            if mods_selected is not None:
                env['NXW_MODS_LIST'] = json.dumps(list(mods_selected))
            else:
                env.pop('NXW_MODS_LIST', None)
            self._write(f'Mods  {mods}\n', 'dim')
        else:
            env.pop('NXW_MODS_LIST', None)
        popen_kw = {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)} if os.name == 'nt' else {'start_new_session': True}
        try:
            self.proc = subprocess.Popen(cmd, cwd=str(REPO), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                         text=True, encoding='utf-8', errors='replace', bufsize=1, **popen_kw)
        except OSError as e: messagebox.showerror('Cannot start the build', str(e)); self.proc = None; return False
        self._hide_cards()
        self.tools_link.pack_forget()
        self.current, self.stages, self.queued_job, self.cancelled, self.stop_queue_on_cancel, self.current_stage = snap['game'], [], snap['queued'], False, False, ''
        self._queue_label()
        self.btn.set('running', 'Starting…', 0.0); self.status.configure(text='', fg=MUTED)
        self._show_cancel_controls(snap['queued'])
        self._sync_controls()
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
        return True

    def _show_cancel_controls(self, queued=False):
        self.cancel.pack_forget()
        self.stop_queue_btn.pack_forget()
        if queued:
            self.cancel.configure(text='Cancel current')
            self.stop_queue_btn.pack(side='right', padx=(14, 0))
            self.cancel.pack(side='right', padx=(14, 0))
        else:
            self.cancel.configure(text='Cancel')
            self.cancel.pack(side='right', padx=(14, 0))

    def _hide_cancel_controls(self):
        self.cancel.pack_forget()
        self.stop_queue_btn.pack_forget()

    def _staged(self, snap, folder, copied, exc):
        self.staging = False
        if self.cancelled:
            self._hide_cancel_controls()
            stop = self.stop_queue_on_cancel
            self.stop_queue_on_cancel = False
            if stop:
                self.running_queue = False
            if snap['queued'] and not stop:
                try:
                    self.library.finish(snap['game'], 'Cancelled', 0, [], '', queued=True, remove_from_queue=True)
                except OSError as err:
                    self.running_queue = False
                    messagebox.showerror('Build history', str(err))
            self.current, self.queued_job, self.cancelled = None, False, False
            self._refresh()
            self.status.configure(text='Build cancelled.', fg=BAD)
            if self.running_queue:
                self.after_idle(self._next)
            return
        if exc is not None:
            self._hide_cancel_controls()
            if snap['queued']:
                self.running_queue = False
                self.live.configure(text='Queue paused. Check the first game and resume.')
            self.current, self.queued_job = None, False
            self._refresh()
            self.status.configure(text='', fg=MUTED)
            messagebox.showerror('Game files', str(exc))
            return
        if not self._launch_build(snap, folder, copied):
            self._hide_cancel_controls()
            if snap['queued']:
                self.running_queue = False
                self.live.configure(text='Queue paused. Check the first game and resume.')
            self.current, self.queued_job = None, False
            self._refresh()

    def _reader(self, p):
        for line in p.stdout:
            line = line.rstrip('\n')
            try: ev = json.loads(line) if line.startswith('{') else None
            except ValueError: ev = None
            self.q.put(('ev', ev) if isinstance(ev, dict) else ('line', line))
        self.q.put(('exit', p.wait()))

    def _terminate_process(self, proc):
        if not proc or proc.poll() is not None:
            return False
        try:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], capture_output=True,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            else:
                try: os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except OSError: proc.terminate()
        except OSError:
            pass
        return True

    def _cancel(self, stop_queue=False):
        if stop_queue:
            self.stop_queue_on_cancel = True
            self.running_queue = False
        elif not self.cancelled:
            self.stop_queue_on_cancel = False
        if self.proc and self.proc.poll() is None:
            self._terminate_process(self.proc)
            if not self.cancelled:
                self._write('Cancelled.\n', 'red')
            self.cancelled = True
        elif self.staging:
            if not self.cancelled:
                self._write('Cancelled.\n', 'red')
            self.cancelled = True
            self.status.configure(text='Stopping queue…' if stop_queue else 'Cancelling staging…', fg=MUTED)
        elif self.maintenance:
            self.maint_cancelled = True
            self._terminate_process(self.maint_proc)
            self.status.configure(text='Cancelling…', fg=MUTED)
            self._write('Cancelling setup…\n', 'red')
        self._sync_controls()

    def _pump(self):
        processed = 0
        more = False
        self._log_batching = True
        try:
            while processed < PUMP_MAX_ITEMS:
                kind, v = self.q.get_nowait()
                processed += 1
                if kind == 'ev': self._event(v)
                elif kind == 'line':
                    if v.strip():
                        cap = parse_capture_ipa(v)
                        if cap: self.cap_info = cap
                        if self.proc:
                            if '[RED]' in v:
                                red_msg = v.split('[RED]', 1)[1].strip() or v.strip()
                                if 'red_errors' in self.__dict__:
                                    self.red_errors.append(red_msg)
                                self.warn.append(v.strip())
                            elif 'Error' in v:
                                err_msg = v.strip()
                                if 'generic_errors' in self.__dict__:
                                    self.generic_errors.append(err_msg)
                                self.warn.append(err_msg)
                        self._write(v + '\n', 'red' if '[RED]' in v or 'Traceback' in v or 'Error' in v else None)
                elif kind == 'staged': self._staged(*v)
                elif kind in ('cache', 'browser'):
                    w, fn = v
                    if w.winfo_exists(): w.after(0, fn)
                elif kind == 'cleaned':
                    w, name, folder, err = v
                    self.cleaning = False
                    if err is not None:
                        self.live.configure(text=f'Could not clean build folder  ·  {name}')
                        messagebox.showerror('Clean build folder', f'Could not delete {folder}:\n{err}',
                                             parent=w if w.winfo_exists() else self)
                    else:
                        self.live.configure(text=f'{name}  ·  Build folder cleared')
                    if w.winfo_exists(): w.redraw()
                elif kind == 'exit': self._done(v)
                elif kind == 'doctor': self._doctor_done(v)
                elif kind == 'updates': self._update_result(*v)
                elif kind == 'scan': self._scan_done(*v)
                elif kind == 'folder_pick': self._handle_folder_pick(*v)
                elif kind == 'update_progress':
                    self._pill(v, MUTED)
                    self._write(v + '\n', 'dim')
                elif kind == 'update_staged': self._finish_self_update(*v)
                elif kind == 'update_error': self._update_error(v)
                elif kind == 'maintenance':
                    self.maintenance = False
                    self.maint_proc = None
                    cancelled = self.maint_cancelled
                    self.maint_cancelled = False
                    maint_kind = self.maint_kind
                    self.maint_kind = ''
                    self._hide_cancel_controls()
                    self._refresh()
                    if cancelled:
                        self._write('Setup cancelled.\n', 'red')
                        if maint_kind == 'xip':
                            self._write('Partial files may remain in win/sdk/out; re-running extraction will overwrite them.\n', 'dim')
                        self.status.configure(text='Setup cancelled.', fg=BAD)
                    elif v == 0:
                        self._write('Setup complete.\n', 'ok')
                        self.status.configure(text='Setup complete.', fg=OK)
                    elif v == 2:
                        self._write('Automated setup complete. Manual Apple downloads are still required before building IPAs (open Toolchain Check from the status pill for instructions).\n', 'pink')
                        self.status.configure(text='Automated setup complete — manual Apple downloads required.', fg=PINK_HI)
                    else:
                        self._write(f'Setup needs attention (exit {v}). See details above.\n', 'red')
                        self.status.configure(text=f'Setup needs attention (exit {v}).', fg=BAD)
                    import importlib, toolchain
                    importlib.invalidate_caches()
                    toolchain.clear_caches()
                    self._sync_controls()
                    self._recheck_doctor()
            more = True
        except queue.Empty: pass
        finally:
            self._log_batching = False
            self._flush_log()
        self.after(16 if more else 80, self._pump)

    def _stage_text(self, k, name, step=''):
        nice = STAGE_NAMES.get(name, name[:1].upper() + name[1:])
        return f'{nice}' + (f'  ·  {step}' if step else '') + f'      {k}/{self.n}'

    def _event(self, ev):
        e = ev.get('ev')
        if e == 'game':
            if self.current is not None:
                for field in ('name', 'title_id', 'version', 'build'):
                    if ev.get(field): self.current[field] = ev[field]
                if ev.get('icon'): self.current['cover'] = ev['icon']
                if ev.get('title_id'):
                    new_id = self.library.rekey(self.current['id'], ev['title_id'], self.current)
                    if self._loaded_id != new_id:
                        self._loaded_id = new_id
        elif e == 'romfs':
            info = parse_romfs_event(ev)
            if info:
                self.out_romfs, self.out_romfs_size, _ = info
        elif e == 'stage':
            k, self.n = ev.get('k', 0), max(ev.get('n', 1), 1); self.k = k
            self.active_stage = self.current_stage = ev.get('name', '')
            state = 'indeterminate' if ev.get('indeterminate') else 'running'
            self.btn.set(state, self._stage_text(k, self.current_stage, ev.get('step', '')), (k - 1) / self.n); self.status.configure(text='')
        elif e == 'step':
            state = 'indeterminate' if ev.get('indeterminate') else 'running'
            self.btn.set(state, self._stage_text(ev.get('k', 1), ev.get('name', ''), ev.get('step', '')))
        elif e == 'progress':
            k, f = ev.get('k', 1), ev.get('frac')
            if f is not None: self.btn.set('running', frac=(k - 1 + f) / self.n)
            parts = []
            if ev.get('done') is not None:
                d, t, u = ev['done'], ev.get('total'), ev.get('unit') or ''
                parts.append((human(d) + (f' of {human(t)}' if t else '')) if u == 'B' else f'{d:,}' + (f' of {t:,}' if t else '') + (f' {u}' if u else ''))
            if ev.get('eta'): parts.append(f'about {int(ev["eta"]) // 60}:{int(ev["eta"]) % 60:02d} left')
            if ev.get('note'): parts.append(ev['note'])
            self.status.configure(text='   ·   '.join(parts))
        elif e == 'stage_end':
            ok = ev.get('ok', True)
            if self.proc:
                self.stages.append(dict(name=ev.get('name', ''), seconds=float(ev.get('elapsed') or 0),
                                        reused='reused' in (ev.get('summary') or ''), ok=ok))
            self._write(f'{"✓" if ok else "✗"}  {ev.get("name", "")}', 'ok' if ok else 'red')
            self._write(f'   {ev.get("elapsed", 0):.0f} s' + (f' · {ev["summary"]}' if ev.get('summary') else '') + '\n', 'dim')
            self.btn.set('running', frac=ev.get('k', 0) / self.n)
        elif e == 'mods':
            self.mod_report = ev
        elif e == 'say':
            msg = ev.get('msg', '')
            if self.current is not None and msg.startswith('work folder (') and '): ' in msg:
                self.current['build'] = msg.split('): ', 1)[1]
            m = re.search(r'done: (.+?\.ipa)\b', msg)
            if m: self.out_ipa = m.group(1)
            cap = parse_capture_ipa(msg)
            if cap: self.cap_info = cap
            if self.proc:
                if '[RED]' in msg:
                    red_msg = msg.split('[RED]', 1)[1].strip() or msg.strip()
                    if 'red_errors' in self.__dict__:
                        self.red_errors.append(red_msg)
                    self.warn.append(red_msg)
                elif 'Error' in msg:
                    err_msg = msg.strip()
                    if 'generic_errors' in self.__dict__:
                        self.generic_errors.append(err_msg)
                    self.warn.append(err_msg)
            self._write(msg + '\n', 'red' if '[RED]' in msg else 'dim')

    def _done(self, rc):
        self.proc = None; self._hide_cancel_controls()
        took = time.time() - self.started
        capture = self.cap_info and Path(self.cap_info[0]).is_file()
        status = ('Cancelled' if self.cancelled else 'Ready' if rc == 0 and self.out_ipa
                  else 'Capture' if capture else 'Failed')
        output = self.out_ipa if status == 'Ready' else self.cap_info[0] if status == 'Capture' else ''
        build_dir = self.current.get('build', '') if self.current else ''
        tid = self.current.get('title_id', '') if self.current else ''
        cur_files = (self.current.get('files') if self.current else None) or self.files
        game_dir = self.build_folder or (str(Path(cur_files[0]).parent) if cur_files else '')
        root_err = select_root_error(self.red_errors, self.generic_errors)
        raw_stage = next((s.get('name', '') for s in reversed(self.stages) if not s.get('ok', True)), '') or self.active_stage or self.current_stage
        fallback_err = f'Builder exit {rc}. Check the stage logs.' if rc else 'Finished, but the log named no IPA.'
        full_error = root_err or (self.warn[-1] if self.warn else fallback_err)
        if status == 'Failed':
            self.current['error'] = full_error[:500]
        remove_from_queue = not (self.cancelled and self.stop_queue_on_cancel)
        try:
            self.library.finish(self.current, status, took, self.stages, output, self.queued_job,
                                remove_from_queue=remove_from_queue)
        except OSError as exc:
            self.running_queue = False
            messagebox.showerror('Build history', str(exc))
        self.live.configure(text=f'{self.current["name"]}   ·   {status}   ·   {duration(took)}')
        self.current, self.queued_job, self.current_stage = None, False, ''
        self.stop_queue_on_cancel = False
        self._queue_label()
        if self.running_queue: self.after_idle(self._next)
        if status == 'Ready':
            self.btn.set('done', 'Build again'); self.btn.frac = 0
            self._sync_controls(keep_done=True)
            self.status.configure(text=f'Finished in {int(took) // 60}:{int(took) % 60:02d}' + (f'   ·   {len(self.warn)} warning(s), see details' if self.warn else ''),
                                  fg=MUTED)
            split = self.split if self.build_split is None else self.build_split
            iml = self.iml if self.build_iml is None else self.build_iml
            path_text, hint_text = format_result_summary(
                self.out_ipa, split=split, iml=iml,
                romfs_path=self.out_romfs, romfs_size=self.out_romfs_size,
            )
            set_responsive_text(self.res_path, path_text)
            set_responsive_text(self.res_hint, hint_text)
            if self.out_romfs:
                self.res_romfs_btn.pack(anchor='e', pady=(6, 0))
            else:
                self.res_romfs_btn.pack_forget()
            mod_summary = format_postbuild_mods_summary(self.mod_report)
            if mod_summary:
                m_text, m_fg = mod_summary
                self.res_mods.configure(text=m_text, fg=m_fg)
                self.res_mods.pack(fill='x', pady=(6, 0))
            else:
                self.res_mods.pack_forget()
            self.result.pack(fill='x', pady=(14, 0), before=self.det if self.details else None)
            self._write(f'\nIPA ready  →  {self.out_ipa}\n', 'ok')
            if self.out_romfs:
                self._write(f'RomFS image  →  {self.out_romfs}\n', 'ok')
            self.after_idle(self._fit_all)
        elif status == 'Capture':
            cap_ipa, dev_dir, dst_dir = self.cap_info
            self._refresh()
            self.status.configure(text=f'Capture IPA ready in {int(took) // 60}:{int(took) % 60:02d} — capture shaders on your iPhone, then press Build IPA again', fg=PINK_HI)
            set_responsive_text(self.cap_path, cap_ipa)
            if dev_dir and dst_dir:
                set_responsive_text(self.cap_hint, f'1) Sideload the capture IPA and run to the title screen (~1 min; blank screen is expected).\n2) Copy "{dev_dir}" to {dst_dir}.\n3) Press Build IPA again.')
            else:
                set_responsive_text(self.cap_hint, 'Sideload the capture IPA, copy the captured shader folder beside your game files, then press Build IPA again.')
            self.cap_card.pack(fill='x', pady=(14, 0), before=self.det if self.details else None)
            self._write(f'\nCapture IPA ready  →  {cap_ipa}\n', 'pink')
            self.after_idle(self._fit_all)
            self.cancelled = False
        elif status == 'Cancelled':
            self._refresh()
            self.status.configure(text='Build cancelled.', fg=BAD)
            self.cancelled = False
        else:
            self._refresh()
            logs_dir = resolve_logs_dir(build_dir=build_dir, game_dir=game_dir, title_id=tid)
            if not logs_dir and cur_files:
                logs_dir = resolve_logs_dir(build_dir=build_dir, game_dir=str(Path(cur_files[0]).parent), title_id=tid)
            failed_stage = STAGE_NAMES.get(raw_stage, raw_stage) if raw_stage else ''
            self.status.configure(text=('Build stopped: ' + root_err[:140] + ('…' if len(root_err) > 140 else '')) if root_err else (f'Build failed during {failed_stage}.' if failed_stage else ('Build stopped. See details.' if rc else 'Finished, but the log named no IPA.')), fg=BAD)
            if status == 'Failed':
                if rc:
                    if logs_dir:
                        self._write(f'\nThe build stopped (exit code {rc}). Stage logs folder: {logs_dir}\n', 'red')
                    else:
                        self._write(f'\nThe build stopped (exit code {rc}) before stage logs were created.\n', 'red')
                    if not self.details: self._toggle_details()
                recent = self.log.get('1.0', 'end-1c').splitlines()[-40:]
                self._show_error_card(full_error, logs_dir, rc, raw_stage, recent, build_dir=build_dir)
            self.cancelled = False

    def _doctor_done(self, results):
        self.doctor_results = results
        self._render_doctor_dialog()
        bad = [r for r in results if r.get('required', True) and not r.get('ok')]
        if not bad:
            self._pill('All tools ready', OK)
            if hasattr(self, '_refresh'): self._refresh()
            return
        is_cfg_err = len(bad) == 1 and bad[0].get('name') == 'toolchain.json'
        auto_bad = [r for r in bad if not r.get('manual', False)]
        manual_bad = [r for r in bad if r.get('manual', False)]
        if is_cfg_err:
            self._pill('Toolchain config error', BAD)
            if hasattr(self, '_refresh'): self._refresh()
            self._write('Toolchain configuration error (click the status pill for details):\n', 'red')
        elif auto_bad:
            self._pill(f'{len(bad)} tool{"s" if len(bad) != 1 else ""} missing', BAD)
            if hasattr(self, '_refresh'): self._refresh()
            self._write('Missing tools (click the status pill for setup options):\n', 'red')
        else:
            self._pill(f'{len(manual_bad)} Apple download{"s" if len(manual_bad) != 1 else ""}', PINK_HI)
            if hasattr(self, '_refresh'): self._refresh()
        for r in auto_bad:
            label = r.get('label') or r.get('name', '')
            guidance = r.get('gui_how') or r.get('how', '')
            detail = r.get('detail', '')
            line = f'  • {label}'
            if is_cfg_err and detail:
                line += f' — {detail}'
            if guidance:
                line += f' — {guidance}'
            self._write(line + '\n', 'red')
        if manual_bad:
            self._write('Manual Apple downloads required (click the status pill for instructions):\n', 'pink')
            for r in manual_bad:
                label = r.get('label') or r.get('name', '')
                guidance = r.get('gui_how') or r.get('how', '')
                self._write(f'  • {label}' + (f' — {guidance}' if guidance else '') + '\n', 'pink')
        if not self.details: self._toggle_details()

    def _open_error_logs(self):
        err = self.last_error or {}
        logs = err.get('logs')
        build = err.get('build')
        if logs and Path(logs).is_dir():
            self._reveal_in_folder(Path(logs))
        elif build and Path(build).is_dir():
            self._reveal_in_folder(Path(build))
        else:
            messagebox.showinfo('Logs', 'No stage logs folder is available for this build.')

    def _retry_build(self):
        self._start()

    def _copy_error(self):
        err = self.last_error or {}
        lines = []
        if err.get('stage'): lines.append(f'Stage: {err["stage"]}')
        if err.get('message'): lines.append(f'Error: {err["message"]}')
        if err.get('logs'): lines.append(f'Logs: {err["logs"]}')
        text = '\n'.join(lines) or 'Build failed.'
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update_idletasks()
        self.status.configure(text='Error details copied to clipboard.', fg=OK)

    def _reveal_in_folder(self, path):
        if not (path and Path(path).exists()): return
        p = Path(path)
        if os.name == 'nt':
            subprocess.run(['explorer', '/select,', str(p)])
        else:
            opener = shutil.which('xdg-open') or shutil.which('open')
            if opener: subprocess.Popen([opener, str(p.parent)])

    def _open_folder(self, path):
        if not (path and Path(path).exists()): return
        p = Path(path)
        if p.is_dir():
            if os.name == 'nt':
                os.startfile(str(p))
            else:
                opener = shutil.which('xdg-open') or shutil.which('open')
                if opener: subprocess.Popen([opener, str(p)])
        else:
            self._reveal_in_folder(p)

    def _show_error_card(self, root_err, logs_dir, exit_code, stage, recent_lines, build_dir=''):
        failed_stage = STAGE_NAMES.get(stage, stage) if stage else ''
        logs_str = str(logs_dir) if logs_dir else ''
        self.err_logs_dir = logs_dir
        self._last_failure = dict(root_error=root_err, exit_code=exit_code, stage=stage,
                                  recent_lines=list(recent_lines), logs_dir=logs_str)
        self.last_error = {'stage': failed_stage, 'message': root_err, 'build': build_dir, 'logs': logs_str, 'rc': exit_code}
        self.err_title.configure(text=f'Build failed during {failed_stage}' if failed_stage else 'Build failed')
        self.err_msg.configure(text=root_err)
        self.err_logs.configure(text=f'Logs: {logs_dir}' if logs_dir else 'No stage logs folder was created for this run.')
        hint = match_error_hint(root_err)
        if hint:
            self.err_hint.configure(text=hint['hint'])
            self.err_hint.pack(fill='x', pady=(4, 0))
        else:
            self.err_hint.pack_forget()
        for wdg in self.err_actions.winfo_children():
            wdg.destroy()
        self.err_open_logs = Ghost(self.err_actions, 'Open logs', self._open_error_logs, bg=ERR_BG)
        self.err_open_logs.pack(side='left', padx=(0, 8))
        self.err_retry = Ghost(self.err_actions, 'Retry build', self._retry_build, bg=ERR_BG)
        self.err_retry.pack(side='left', padx=(0, 8))
        self.err_check_tools = Ghost(self.err_actions, 'Check tools', self._open_doctor, bg=ERR_BG)
        self.err_check_tools.pack(side='left', padx=(0, 8))
        self.err_copy = Ghost(self.err_actions, 'Copy error', self._copy_error, bg=ERR_BG)
        self.err_copy.pack(side='left', padx=(0, 8))
        Ghost(self.err_actions, 'Copy diagnostics', self._copy_diagnostics, bg=ERR_BG).pack(side='left', padx=(0, 8))
        if hint:
            Ghost(self.err_actions, hint['label'], lambda a=hint['action']: self._run_error_hint(a), bg=ERR_BG).pack(side='left')
        self.err_card.pack(fill='x', pady=(14, 0), before=self.det if self.details else None)
        self.after_idle(self._fit_all)

    def _open_err_logs(self):
        self._open_folder(self.err_logs_dir)

    def _copy_diagnostics(self):
        info = self._last_failure or {}
        text = format_diagnostics(
            root_error=info.get('root_error', ''),
            exit_code=info.get('exit_code'),
            stage=info.get('stage', ''),
            doctor_results=self.doctor_results or None,
            recent_lines=info.get('recent_lines') or (),
            logs_dir=info.get('logs_dir', ''),
        )
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update_idletasks()
        self.status.configure(text='Diagnostics copied to clipboard (home paths redacted).', fg=OK)

    def _run_error_hint(self, action):
        if action == 'install_nsz':
            self._maintenance([console_python(), '-m', 'pip', 'install', 'nsz'])
        elif action == 'pick_keys':
            self._pick_keys()
        elif action == 'open_doctor':
            self._open_doctor()

    def _open_out(self):
        self._reveal_in_folder(self.out_ipa)

    def _open_romfs(self):
        self._reveal_in_folder(self.out_romfs)

    def _open_capture(self):
        if self.cap_info:
            self._reveal_in_folder(self.cap_info[0])

    def _flush_log(self):
        buf = getattr(self, '_log_buf', None)
        if not buf: return
        pending = buf[:]
        buf.clear()
        runs, parts, cur_tag = [], [], pending[0][1]
        for text, tag in pending:
            if tag == cur_tag:
                parts.append(text)
            else:
                runs.append((''.join(parts), cur_tag))
                parts, cur_tag = [text], tag
        runs.append((''.join(parts), cur_tag))
        self.log.configure(state='normal')
        try:
            for chunk, tag in runs:
                self.log.insert('end', chunk, tag)
            line_s, col_s = self.log.index('end-1c').split('.')
            total_lines = int(line_s) - (1 if col_s == '0' else 0)
            if total_lines > MAX_LOG_LINES:
                self.log.delete('1.0', f'{total_lines - MAX_LOG_LINES + 1}.0')
            self.log.see('end')
        finally:
            self.log.configure(state='disabled')

    def _write(self, text, tag=None):
        if not text: return
        buf = getattr(self, '_log_buf', None)
        if buf is None:
            self._log_buf = buf = []
        buf.append((text, tag))
        if not getattr(self, '_log_batching', False):
            self._flush_log()

    def _clear_log(self):
        buf = getattr(self, '_log_buf', None)
        if buf is not None:
            buf.clear()
        self.log.configure(state='normal')
        try:
            self.log.delete('1.0', 'end')
        finally:
            self.log.configure(state='disabled')

    def _close(self):
        if self.updating:
            messagebox.showinfo('Update in progress', 'Let the update finish before closing the builder.'); return
        if self.cleaning:
            messagebox.showinfo('Task running', 'Let the current task finish before closing the builder.'); return
        if self.maintenance:
            if not messagebox.askyesno('Setup running', 'Stop setup and close?'): return
            self._cancel()
        elif (self.proc and self.proc.poll() is None) or self.staging:
            if not messagebox.askyesno('Build running', 'Stop the build and close?'): return
            self._cancel(stop_queue=True)
        self._save_prefs()
        self.destroy()


def report_startup_error(exc):
    tb = traceback.format_exc()
    log_path = STATE / 'gui_crash.log'
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        log_path.write_text(tb, encoding='utf-8')
    except OSError:
        log_path = None
    if sys.stderr:
        try: sys.stderr.write(tb)
        except OSError: pass
    try:
        import ctypes
        windll = getattr(ctypes, 'windll', None)
        if windll is not None:
            msg = f'NXNative Windows Builder failed to start:\n\n{exc}'
            if log_path is not None:
                msg += f'\n\nTraceback saved to:\n{log_path}'
            windll.user32.MessageBoxW(0, msg, 'NXNative Windows Builder', 0x10)
    except Exception:
        pass


def main():
    try:
        try:
            import ctypes
            windll = getattr(ctypes, 'windll', None)
            if windll is not None:
                windll.shcore.SetProcessDpiAwareness(1)   # sharp text on scaled displays
        except Exception: pass
        App().mainloop()
    except Exception as exc:
        report_startup_error(exc)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
