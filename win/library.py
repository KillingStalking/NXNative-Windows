"""Local game selections, build records and disposable compiler files for the Windows GUI."""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any

WIN = Path(__file__).resolve().parent
ROOT = WIN.parent
EXTENSIONS = ('.nsp', '.xci', '.nsz', '.xcz', '.nup')
SKIP_DIR_SUFFIXES = ('_nxw', '_build')
SKIP_DIR_NAMES = frozenset({'mods'})
TITLE_ID_RE = re.compile(r'\[([0-9a-fA-F]{16})\]')
PACKAGE_EXTENSIONS = ('.nsp', '.xci', '.nsz', '.xcz')
GLOBAL_DEFAULTS = dict(lang='Auto', pso_ios_min='Auto', show_fps=True, split=False,
                       iml=True, out='', achievements=True, mods_enabled=True,
                       build_root='', shader_files=False, delete_extracted=False)
GAME_DEFAULTS = dict(app_name='', bundle_id='', icon='', mods_dir='',
                     work_dir='', aoc_dir='', program='', package='',
                     mods_selected=None, mods_order=None)
DEFAULTS = {**GAME_DEFAULTS, **GLOBAL_DEFAULTS}


def _has_packages(folder):
    try:
        return any(p.is_file() and p.suffix.lower() in PACKAGE_EXTENSIONS for p in folder.iterdir())
    except OSError:
        return False


def is_dump_folder(path):
    """Whether path is an extracted Switch / Switch 2 dump folder (base/exefs, exefs/main.npdm, or updates/<ver>/exefs/main.npdm)."""
    p = Path(path)
    if not p.is_dir() or _has_packages(p):
        return False
    if (p / 'base' / 'exefs').is_dir() or (p / 'exefs' / 'main.npdm').is_file():
        return True
    updates = p / 'updates'
    if updates.is_dir():
        try:
            if any(c.is_dir() and c.name.isdigit() and (c / 'exefs' / 'main.npdm').is_file() for c in updates.iterdir()):
                return True
        except OSError:
            pass
    return False


def is_existing_build_folder(path):
    """Whether path is an existing <TitleID>_build folder containing extract/v*."""
    p = Path(path)
    if not p.is_dir() or _has_packages(p):
        return False
    ex = p / 'extract'
    if not ex.is_dir():
        return False
    try:
        return any(c.is_dir() and re.fullmatch(r'v(?:0|[1-9]\d*)', c.name) for c in ex.iterdir())
    except OSError:
        return False


def is_game_folder(path):
    """Whether path is a directly buildable game directory (extracted dump or existing build folder)."""
    return is_dump_folder(path) or is_existing_build_folder(path)


def is_mods_folder(path):
    """Whether path looks like a Switch mods folder rather than a game dump or build folder."""
    p = Path(path)
    if not p.is_dir() or is_game_folder(p):
        return False
    if p.name.lower() == 'mods':
        return True
    if (p / 'romfs').is_dir() or ((p / 'exefs').is_dir() and not (p / 'exefs' / 'main.npdm').is_file()):
        return True
    try:
        for child in p.iterdir():
            if child.is_file() and child.suffix.lower() in ('.ips', '.pchtxt'):
                return True
            if child.is_dir() and not (child / 'exefs' / 'main.npdm').is_file():
                if (child / 'romfs').is_dir() or (child / 'exefs').is_dir():
                    return True
    except OSError:
        pass
    return False


def requires_keys(files):
    """Whether the current selection needs prod.keys (.nup, dump folders, and existing build folders do not)."""
    if not files:
        return False
    if all(Path(f).suffix.lower() == '.nup' for f in files):
        return False
    if len(files) == 1 and is_game_folder(files[0]):
        return False
    return True


STAGE_SPACE_MARGIN = 64 * 1024 * 1024
BUILD_MIN_FREE = 512 * 1024 * 1024
OUT_MIN_FREE = 256 * 1024 * 1024


def _format_bytes(n):
    if n >= 2**30: return f'{n / 2**30:.2f} GB'
    return f'{n / 2**20:.1f} MB'


def _stamp(path):
    stat = path.stat()
    return [str(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]


def _drive_root(path):
    """Return the drive or external volume mount root for path."""
    raw = str(path)
    if m := re.match(r'^([A-Za-z]:[\\/])', raw):
        return Path(m.group(1))
    if m := re.match(r'^(\\\\[^\\/]+[\\/][^\\/]+)', raw):
        return Path(m.group(1))
    p = Path(path)
    parts = p.parts
    if len(parts) >= 3 and parts[0] == '/' and parts[1] in ('Volumes', 'mnt'):
        return Path('/', parts[1], parts[2])
    if len(parts) >= 4 and parts[0] == '/' and parts[1] == 'media':
        return Path('/', parts[1], parts[2], parts[3])
    return Path(p.anchor) if p.anchor else p.resolve().anchor and Path(p.resolve().anchor) or Path('.')


def _ensure_drive_mounted(path, label):
    root = _drive_root(path)
    try:
        if not root.exists():
            raise OSError(f'{label} drive is not connected or accessible: {root}. Connect the drive or choose another location.')
    except OSError as exc:
        if 'not connected' in str(exc): raise
        raise OSError(f'{label} drive is not connected or accessible: {root} ({exc}).') from exc
    return root


def preflight_build_storage(files, out='', split=False, *, build_min_free=BUILD_MIN_FREE, out_min_free=OUT_MIN_FREE):
    """Verify game drive, build volume, and custom output drive are mounted with sufficient free space."""
    if not files:
        raise ValueError('Choose a game file first.')
    input_bytes = 0
    for f in files:
        p = Path(f)
        _ensure_drive_mounted(p, 'Game')
        if not p.parent.is_dir():
            raise OSError(f'Game folder is not available: {p.parent}. Connect the drive or choose another location.')
        if p.is_dir() and len(files) == 1 and is_game_folder(p):
            continue
        if not p.is_file():
            raise FileNotFoundError(f'Game file not found: {p}')
        input_bytes += p.stat().st_size

    first = Path(files[0]).resolve()
    build_dir = first if first.is_dir() else first.parent
    build_need = max(build_min_free, input_bytes * 2 + STAGE_SPACE_MARGIN)
    out_dir = None
    out_need = 0
    if out:
        out_path = Path(out)
        _ensure_drive_mounted(out_path, 'Output')
        out_dir = out_path.parent
        if not out_dir.is_dir():
            raise OSError(f'Output folder is not available: {out_dir}. Connect the drive or choose an existing folder.')
        out_need = max(out_min_free, (STAGE_SPACE_MARGIN if split else input_bytes + STAGE_SPACE_MARGIN))

    same_volume = False
    if out_dir is not None:
        try:
            same_volume = build_dir.stat().st_dev == out_dir.stat().st_dev
        except OSError:
            same_volume = False

    if same_volume:
        total_need = build_need + (0 if split else input_bytes)
        try:
            free = shutil.disk_usage(build_dir).free
        except OSError as exc:
            raise OSError(f'Cannot read free space on build volume {build_dir}: {exc}') from exc
        if free < total_need:
            raise OSError(
                f'Not enough free space on {build_dir}: need {_format_bytes(total_need)}, '
                f'only {_format_bytes(free)} available. Free up disk space or clear the build cache.'
            )
    else:
        try:
            free = shutil.disk_usage(build_dir).free
        except OSError as exc:
            raise OSError(f'Cannot read free space on build volume {build_dir}: {exc}') from exc
        if free < build_need:
            raise OSError(
                f'Not enough free space on build volume {build_dir}: need {_format_bytes(build_need)}, '
                f'only {_format_bytes(free)} available. Free up disk space or clear the build cache.'
            )
        if out_dir is not None:
            try:
                out_free = shutil.disk_usage(out_dir).free
            except OSError as exc:
                raise OSError(f'Cannot read free space on output volume {out_dir}: {exc}') from exc
            if out_free < out_need:
                raise OSError(
                    f'Not enough free space on output volume {out_dir}: need {_format_bytes(out_need)}, '
                    f'only {_format_bytes(out_free)} available. Free up disk space or choose another output drive.'
                )


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        except Exception:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


SPLIT_RECOMMEND_BYTES = 4 * 2**30
CAPTURE_DIRS = ('vk_capture', 'gl_capture', 'glslc_capture')


def read_profile(tid, root=ROOT):
    """Read bundled profile metadata and companion files from dm/games/<tid>/, or None if unprofiled."""
    if not tid or not re.fullmatch(r'[0-9A-Fa-f]{16}', tid):
        return None
    tid = tid.upper()
    folder = Path(root) / 'dm/games' / tid
    tsv = folder / 'game.tsv'
    try:
        lines = tsv.read_text(encoding='utf-8').splitlines()
    except OSError:
        return None
    name = ''
    builds = []
    package = ''
    shader_versions = []
    fps_target = ''
    for row in lines:
        if not row or row.startswith('#'):
            continue
        parts = row.split('\t')
        key_name = parts[0]
        if key_name == 'name' and len(parts) >= 2:
            name = parts[1].strip()
        elif key_name == 'build' and len(parts) >= 3:
            builds.append((parts[1].strip(), parts[2].strip()))
        elif key_name == 'package' and len(parts) >= 2:
            package = parts[1].strip()
        elif key_name == 'shader_versions' and len(parts) >= 2:
            shader_versions = parts[1].split()
        elif key_name == 'fps_target' and len(parts) >= 2:
            fps_target = parts[1].strip()
    return dict(
        title_id=tid,
        name=name,
        builds=builds,
        package=package,
        shader_versions=shader_versions,
        fps_target=fps_target,
        has_patches=(folder / 'patches.py').is_file(),
        has_vk_capture=(folder / 'vk_capture.tsv').is_file(),
        has_gl_capture=(folder / 'gl_capture.tsv').is_file(),
    )


def _canonical_tid(value):
    tid = (value or '').strip().upper()
    return tid if re.fullmatch(r'[0-9A-F]{16}', tid) else ''


def identify(files, root=ROOT):
    """Prefer the base title, even when an update or DLC was selected first."""
    if not files:
        return dict(title_id='', name='', version='')
    ids = [m[1].upper() for f in files if (m := re.search(r'\[([0-9a-fA-F]{16})\]', Path(f).name))]
    if not ids:
        ids = [m[1].upper() for f in files if (m := re.fullmatch(r'([0-9a-fA-F]{16})_build', Path(f).name, re.I))]
    tid = next((i for i in ids if i.endswith('000')), '')
    if not tid and ids:
        tid = next((i[:-3] + '000' for i in ids if i.endswith('800')), ids[0])
    first = Path(files[0])
    stem = first.name if first.is_dir() else first.stem
    name = re.split(r'\s*\[(?:[0-9a-fA-F]{16}|v\d+)\]', stem)[0].strip() or stem
    version = max((int(v) for f in files for v in re.findall(r'\[v(\d+)\]', Path(f).name, re.I)), default=None)
    if tid:
        profile = read_profile(tid, root=root)
        if profile and profile['name']:
            name = profile['name']
    return dict(title_id=tid, name=name, version=f'v{version}' if version is not None else '')


def _format_size_gb(size_bytes):
    return f'{size_bytes / 2**30:.2f} GB'


def assess_compatibility(files, split=False, root=ROOT) -> dict[str, Any]:
    """Run a fast local pre-build compatibility check on selected files and package mode."""
    files = list(files or ())
    if not files:
        return dict(title_id='', name='', version='', profile=None, total_bytes=0, warnings=[])

    info = identify(files, root=root)
    tid = info['title_id']
    version = info['version']
    profile = read_profile(tid, root=root) if tid else None
    warnings = []

    if tid and profile is None:
        warnings.append(dict(
            code='unprofiled',
            title='No bundled profile',
            detail=f'Title ID {tid} is not in dm/games/. The builder will generate a provisional profile automatically.',
            action=None,
        ))
    elif profile is not None:
        ids = [m[1].upper() for f in files if (m := re.search(r'\[([0-9a-fA-F]{16})\]', Path(f).name))]
        has_update = any(i.endswith('800') for i in ids)
        builds = profile['builds']
        if builds:
            registered = {tag.lower() for tag, _ in builds}
            effective_ver = version.lower() if version else ('v0' if not has_update else '')
            if effective_ver and effective_ver not in registered:
                tested = ', '.join(f'{disp} / {tag}' for tag, disp in builds)
                selected_label = version if version else 'base only (v0)'
                if profile['fps_target']:
                    patch_note = f'Version-bound patches (such as {profile["fps_target"]} fps fixes) may be skipped.'
                elif profile['has_patches']:
                    patch_note = 'Version-bound patches may be skipped.'
                else:
                    patch_note = 'The builder will use a derived profile for this version.'
                warnings.append(dict(
                    code='version_mismatch',
                    title='Untested game version',
                    detail=f'Selected {selected_label}, but this profile was tested on {tested}. {patch_note}',
                    action=None,
                ))

        if profile['has_vk_capture'] or profile['has_gl_capture']:
            parents = {Path(f).parent for f in files}
            has_capture = any((parent / cap).is_dir() for parent in parents for cap in CAPTURE_DIRS)
            if not has_capture:
                api = 'Vulkan' if profile['has_vk_capture'] else 'OpenGL'
                warnings.append(dict(
                    code='shader_capture',
                    title='Runtime shader capture required',
                    detail=(f'This {api} game compiles shaders at runtime and no capture folder was found beside your game files. '
                            'The first run will build a capture IPA.'),
                    action=None,
                ))

    total_bytes = 0
    for f in files:
        try:
            total_bytes += Path(f).stat().st_size
        except OSError:
            pass

    if not split and total_bytes > SPLIT_RECOMMEND_BYTES:
        warnings.append(dict(
            code='oversized_single_ipa',
            title='Large input for Single IPA',
            detail=(f'Selected files total {_format_size_gb(total_bytes)}, which exceeds the 4 GB Single IPA recommendation. '
                    'Switch to App + data folder for faster signing and installation.'),
            action='switch_split',
        ))

    return dict(
        title_id=tid,
        name=info['name'],
        version=version,
        profile=profile,
        total_bytes=total_bytes,
        warnings=warnings,
    )


def path_hash(files):
    """Stable 24-char digest of sorted normalized absolute file paths."""
    paths = sorted(os.path.normcase(os.path.abspath(f)) for f in files)
    return hashlib.sha256('\0'.join(paths).encode()).hexdigest()[:24]


def key(files, title_id=None):
    """Resolve canonical library key from 16-char base title ID, falling back to 24-char path hash."""
    tid = _canonical_tid(title_id) if title_id is not None else (_canonical_tid(identify(files)['title_id']) if files else '')
    return tid or path_hash(files)


def selection(files, prefs) -> dict[str, Any]:
    files = list(map(str, files))
    if not files:
        raise ValueError('Choose a game file first.')
    if len(files) == 1 and is_game_folder(files[0]):
        return dict(id=key(files), files=files, **identify(files),
                    options={k: prefs.get(k, v) for k, v in DEFAULTS.items()})
    if any(Path(f).is_dir() for f in files):
        raise ValueError('Add each extracted dump or build folder as a separate game.')
    if any(Path(f).suffix.lower() not in EXTENSIONS for f in files):
        raise ValueError('Choose a game file first.')
    if any(f.lower().endswith('.nup') for f in files) and len(files) != 1:
        raise ValueError('Add each NUP as a separate game.')
    if len({Path(f).name.casefold() for f in files}) != len(files):
        raise ValueError('Two selected files have the same name. Select only one copy.')
    if len({m[1].upper() for f in files if (m := re.search(r'\[([0-9a-fA-F]{13}000)\]', Path(f).name))}) > 1:
        raise ValueError('Add each base game separately, together with its own update and DLC.')
    info = identify(files)
    return dict(id=key(files, info['title_id']), files=files, **info,
                options={k: copy.deepcopy(prefs.get(k, v)) for k, v in DEFAULTS.items()})


def _canonical_path(path):
    try:
        resolved = os.path.realpath(path)
    except OSError:
        resolved = os.path.abspath(path)
    return os.path.normcase(resolved)


def _skip_subdir(name):
    low = name.lower()
    return name.startswith('.') or low in SKIP_DIR_NAMES or low.endswith(SKIP_DIR_SUFFIXES)


def _base_title_id(tid_hex, known_bases=()):
    """Map a 16-hex Switch Title ID to its base (...000) Title ID."""
    tid = int(tid_hex, 16)
    low = tid & 0xFFF
    if low == 0x000:
        return tid_hex.upper()
    if low == 0x800:
        return f'{tid & ~0xFFF:016X}'
    same = f'{tid & ~0xFFF:016X}'
    prev = f'{(tid & ~0xFFF) - 0x1000:016X}' if (tid & ~0xFFF) >= 0x1000 else ''
    if prev and prev in known_bases:
        return prev
    if same in known_bases:
        return same
    if prev and ((tid >> 12) & 1) == 1:
        return prev
    return same


def _file_sort_key(path, tid_hex=''):
    low = int(tid_hex, 16) & 0xFFF if tid_hex else 0xFFF
    rank = 0 if low == 0x000 else 1 if low == 0x800 else 2
    ver = max((int(v) for v in re.findall(r'\[v(\d+)\]', Path(path).name, re.I)), default=-1)
    return (rank, -ver, os.path.normcase(str(path)))


def discover(directories, max_depth=3, prefs=None, is_cancelled=None) -> dict[str, Any]:
    """Recursively scan directories up to max_depth, grouping game files by base Title ID.

    Mirrors upstream GameBundle.discover: deduplicates canonical scan roots and visited
    directories (preventing symlink loops), skips generated staging/build/hidden/mods
    folders, checks is_cancelled at directory boundaries, and enforces selection()
    invariants on every returned game.
    """
    prefs = prefs or {}
    seen_roots = set()
    seen_dirs = set()
    seen_files = set()
    discovered_files = []
    cancelled = False

    def check_cancelled():
        nonlocal cancelled
        if is_cancelled and is_cancelled():
            cancelled = True
            return True
        return False

    def scan(directory, depth):
        if depth > max_depth or check_cancelled():
            return
        canon_dir = _canonical_path(directory)
        if canon_dir in seen_dirs:
            return
        seen_dirs.add(canon_dir)
        try:
            with os.scandir(directory) as it:
                entries = sorted(it, key=lambda e: e.name.casefold())
        except OSError:
            return

        subdirs = []
        for entry in entries:
            if check_cancelled():
                return
            try:
                if entry.is_dir(follow_symlinks=True):
                    if depth < max_depth and not _skip_subdir(entry.name):
                        subdirs.append(entry.path)
                    continue
                if not entry.is_file(follow_symlinks=True):
                    continue
            except OSError:
                continue
            if Path(entry.name).suffix.lower() not in EXTENSIONS:
                continue
            canon_file = _canonical_path(entry.path)
            if canon_file not in seen_files:
                seen_files.add(canon_file)
                discovered_files.append(str(Path(entry.path)))

        for sub in subdirs:
            if check_cancelled():
                return
            scan(sub, depth + 1)

    for raw in directories:
        if check_cancelled():
            break
        if not raw:
            continue
        p = Path(raw)
        try:
            if not p.is_dir():
                continue
        except OSError:
            continue
        canon_root = _canonical_path(p)
        if canon_root in seen_roots:
            continue
        seen_roots.add(canon_root)
        scan(str(p), 0)

    if cancelled or check_cancelled():
        return dict(games=[], skipped=[], cancelled=True)

    # Separate independent .nup files, tagged Switch files, and untagged files.
    nups = []
    tagged = []
    skipped = []
    for path in discovered_files:
        p = Path(path)
        if p.suffix.lower() == '.nup':
            nups.append(path)
            continue
        m = TITLE_ID_RE.search(p.name)
        if not m:
            skipped.append(dict(path=path, reason='untagged'))
            continue
        tagged.append((path, m.group(1).upper()))

    # Determine known base Title IDs from base (...000) and update (...800) files first
    # so DLC files (base + 0x1000 + index or same-prefix) attach to the right base.
    known_bases = set()
    for _, tid_hex in tagged:
        low = int(tid_hex, 16) & 0xFFF
        if low in (0x000, 0x800):
            known_bases.add(f'{int(tid_hex, 16) & ~0xFFF:016X}')

    groups = {}
    for path, tid_hex in tagged:
        base_tid = _base_title_id(tid_hex, known_bases)
        groups.setdefault(base_tid, []).append((path, tid_hex))

    games = []
    for path in nups:
        try:
            games.append(selection([path], prefs))
        except ValueError:
            skipped.append(dict(path=path, reason='conflict'))

    for _, items in groups.items():
        items.sort(key=lambda item: _file_sort_key(item[0], item[1]))
        group_files = []
        seen_names = set()
        for path, _ in items:
            folded = Path(path).name.casefold()
            if folded in seen_names:
                skipped.append(dict(path=path, reason='conflict'))
                continue
            seen_names.add(folded)
            group_files.append(path)
        if not group_files:
            continue
        try:
            games.append(selection(group_files, prefs))
        except ValueError:
            for path in group_files:
                skipped.append(dict(path=path, reason='conflict'))

    games.sort(key=lambda g: (g['name'].casefold(), g['title_id'], g['id']))
    return dict(games=games, skipped=skipped, cancelled=False)


def stage_folder(files):
    """Keep distinct selections and extraction caches separate. Never remove game inputs."""
    files = [Path(f).resolve() for f in files]
    if len(files) == 1 and is_game_folder(files[0]):
        return files[0], None
    info = selection(files, {})
    parent = files[0].parent
    def inputs(folder):
        return {p for p in folder.iterdir() if p.suffix.lower() in EXTENSIONS and p.is_file()}
    if inputs(parent) == set(files): return parent, None
    label = info['title_id'] or files[0].stem[:40]
    dst = parent / f'{label}_{path_hash(files)[:12]}_nxw'
    dst.mkdir(exist_ok=True)
    if dst.resolve() != dst or inputs(dst) - {dst / f.name for f in files}:
        raise OSError(f'Unexpected files or redirect in {dst}. Move the folder before building.')
    manifest = dst / '.nxnative-copies.json'
    try:
        copies = json.loads(manifest.read_text(encoding='utf-8'))
    except FileNotFoundError:
        copies = {}
    to_copy = []
    for source in files:
        target = dst / source.name
        if target.is_symlink(): raise OSError(f'Unexpected link at {target}')
        if target.exists():
            if target.samefile(source): continue
            previous = copies.get(source.name)
            if not previous or previous[1] != _stamp(target):
                raise OSError(f'Cannot replace an unrelated file at {target}')
            if previous[0] == _stamp(source): continue
        else:
            try:
                os.link(source, target)
                continue
            except OSError: pass
        to_copy.append((source, target))

    if to_copy:
        needed = sum(src.stat().st_size for src, _ in to_copy) + STAGE_SPACE_MARGIN
        free = shutil.disk_usage(dst).free
        if free < needed:
            raise OSError(
                f'Not enough free space in {dst} to stage game files: '
                f'need {_format_bytes(needed)}, only {_format_bytes(free)} available.'
            )

    copied = []
    for source, target in to_copy:
        with tempfile.NamedTemporaryFile(dir=dst, delete=False) as f:
            tmp = Path(f.name)
        try:
            before = _stamp(source)
            shutil.copy2(source, tmp)
            if _stamp(source) != before: raise OSError(f'File changed during copy at {source}')
            tmp.replace(target)
            copies[source.name] = [before, _stamp(target)]
            save(manifest, copies)
            copied.append(source.name)
        finally:
            tmp.unlink(missing_ok=True)
    return dst, copied


def _norm_files(files):
    return sorted(os.path.normcase(os.path.abspath(str(f))) for f in files)


def _entry_rank(entry, order=0):
    files = entry.get('files') or []
    files_exist = 1 if files and all(Path(f).is_file() for f in files) else 0
    return (float(entry.get('when') or 0), 1 if entry.get('ipa') else 0, files_exist, order)


def _merge_entries(primary, secondary, canonical_id):
    merged = copy.deepcopy(primary)
    for k in ('name', 'version', 'cover', 'build', 'status', 'ipa', 'elapsed', 'when', 'files'):
        if not merged.get(k) and secondary.get(k):
            merged[k] = copy.deepcopy(secondary[k])
    p_opts = merged.get('options') or {}
    s_opts = secondary.get('options') or {}
    merged['options'] = {k: p_opts.get(k, s_opts.get(k, v)) for k, v in DEFAULTS.items()}
    merged['id'] = canonical_id
    if _canonical_tid(canonical_id):
        merged['title_id'] = canonical_id
    return merged


class Library:
    def __init__(self, path):
        self.path = Path(path)
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            data = {}
        except ValueError:
            self.path.rename(self.path.with_suffix(f'.{time.time_ns()}.damaged'))
            data = {}
        self.games = data.get('games', {})
        self.queue = data.get('queue', [])
        self.history = data.get('history', [])
        if self._migrate() and self.path.exists():
            self.save()

    def _canonical_id_for(self, entry, fallback_id=''):
        tid = _canonical_tid(entry.get('title_id'))
        if not tid and entry.get('files'):
            tid = _canonical_tid(identify(entry['files'])['title_id'])
        return tid or entry.get('id') or fallback_id

    def _migrate(self):
        changed = False
        id_map = {}
        new_games = {}
        ranks = {}
        for idx, (old_key, raw) in enumerate(self.games.items()):
            entry = copy.deepcopy(raw)
            old_id = entry.get('id') or old_key
            cid = self._canonical_id_for(entry, old_id)
            if cid != old_key or cid != entry.get('id') or (_canonical_tid(cid) and entry.get('title_id') != cid):
                changed = True
            id_map[old_key] = cid
            if old_id:
                id_map[old_id] = cid
            rank = _entry_rank(entry, idx)
            if cid in new_games:
                changed = True
                if rank >= ranks[cid]:
                    new_games[cid] = _merge_entries(entry, new_games[cid], cid)
                    ranks[cid] = rank
                else:
                    new_games[cid] = _merge_entries(new_games[cid], entry, cid)
            else:
                entry['id'] = cid
                if _canonical_tid(cid):
                    entry['title_id'] = cid
                new_games[cid] = entry
                ranks[cid] = rank
        self.games = new_games

        for h in self.history:
            old_id = h.get('id', '')
            cid = id_map.get(old_id) or self._canonical_id_for(h, old_id)
            if cid != old_id or (_canonical_tid(cid) and h.get('title_id') != cid):
                h['id'] = cid
                if _canonical_tid(cid):
                    h['title_id'] = cid
                changed = True

        new_queue = []
        seen_q = set()
        for q in self.queue:
            old_id = q.get('id', '')
            cid = id_map.get(old_id) or self._canonical_id_for(q, old_id)
            if cid != old_id or (_canonical_tid(cid) and q.get('title_id') != cid):
                q['id'] = cid
                if _canonical_tid(cid):
                    q['title_id'] = cid
                changed = True
            if cid in seen_q:
                changed = True
                continue
            seen_q.add(cid)
            new_queue.append(q)
        self.queue = new_queue
        return changed

    def save(self):
        save(self.path, dict(games=self.games, queue=self.queue, history=self.history))

    def remember(self, game):
        old = self.games.get(game['id'])
        if old:
            if not game.get('title_id') and old.get('title_id'):
                game['title_id'] = old['title_id']
            if old.get('name'):
                game['name'] = old['name']
            if not game.get('version') and old.get('version'):
                old_files = _norm_files(old.get('files') or [])
                new_files = _norm_files(game.get('files') or [])
                if old_files == new_files or not re.fullmatch(r'v\d+', old['version']):
                    game['version'] = old['version']
            for k in ('cover', 'build', 'status', 'ipa', 'elapsed', 'when'):
                if k in old and not game.get(k):
                    game[k] = old[k]
        self.games[game['id']] = game
        self.save()
        return game

    def reconcile(self, discovered, roots=()):
        """Incrementally merge discovered games into library.json without deleting entries.

        Matches existing entries by exact file key first, then by matching Title ID within
        the same directory tree so added/updated patches preserve saved options, cover art,
        and build records.
        """
        discovered_ids = {g['id'] for g in discovered}
        norm_roots = []
        for r in roots:
            if not r:
                continue
            try:
                norm_roots.append(Path(r).resolve())
            except OSError:
                norm_roots.append(Path(r).absolute())

        def _under_root(path_obj):
            try:
                rp = path_obj.resolve()
            except OSError:
                rp = path_obj.absolute()
            best = None
            for root in norm_roots:
                try:
                    rp.relative_to(root)
                except ValueError:
                    continue
                if best is None or len(str(root)) > len(str(best)):
                    best = root
            return best

        def _same_tree(old_files, new_files):
            old_norm = {os.path.normcase(os.path.abspath(f)) for f in old_files}
            new_norm = {os.path.normcase(os.path.abspath(f)) for f in new_files}
            if old_norm & new_norm:
                return True
            old_parents = [Path(f).parent for f in old_files]
            new_parents = [Path(f).parent for f in new_files]
            for op in old_parents:
                for np in new_parents:
                    try:
                        orp, nrp = op.resolve(), np.resolve()
                    except OSError:
                        orp, nrp = op.absolute(), np.absolute()
                    if orp == nrp or orp in nrp.parents or nrp in orp.parents:
                        return True
                    oroot, nroot = _under_root(orp), _under_root(nrp)
                    if oroot is not None and oroot == nroot:
                        return True
            return False

        added = updated = unchanged = 0
        claimed_old_ids = set(discovered_ids)

        for new_game in discovered:
            gid = new_game['id']
            if gid in self.games:
                old = self.games[gid]
                if _norm_files(old.get('files') or []) != _norm_files(new_game.get('files') or []):
                    merged = copy.deepcopy(new_game)
                    if 'options' in old:
                        merged['options'] = copy.deepcopy(old['options'])
                    for field in ('cover', 'build', 'status', 'ipa', 'elapsed', 'when'):
                        if field in old:
                            merged[field] = old[field]
                    if not merged.get('name') and old.get('name'):
                        merged['name'] = old['name']
                    self.games[gid] = merged
                    updated += 1
                else:
                    unchanged += 1
                continue

            matched_id = None
            tid = (new_game.get('title_id') or '').upper()
            if tid:
                for old_id, old in list(self.games.items()):
                    if old_id in claimed_old_ids:
                        continue
                    if (old.get('title_id') or '').upper() != tid:
                        continue
                    if _same_tree(old.get('files', []), new_game.get('files', [])):
                        matched_id = old_id
                        break

            if matched_id is not None:
                claimed_old_ids.add(matched_id)
                old = self.games.pop(matched_id)
                merged = copy.deepcopy(new_game)
                if 'options' in old:
                    merged['options'] = copy.deepcopy(old['options'])
                for field in ('cover', 'build', 'status', 'ipa', 'elapsed', 'when'):
                    if field in old:
                        merged[field] = old[field]
                if not merged.get('name') and old.get('name'):
                    merged['name'] = old['name']
                self.games[gid] = merged
                updated += 1
            else:
                self.games[gid] = copy.deepcopy(new_game)
                added += 1

        if added or updated:
            self.save()
        return dict(total=len(discovered), added=added, updated=updated, unchanged=unchanged)

    def sync_selection(self, files):
        """Update stored file paths and version metadata for an existing title ID without losing options."""
        try:
            info = selection(files, {})
        except ValueError:
            return None
        old = self.games.get(info['id'])
        if not old:
            return None
        changed = False
        new_files = info['files']
        old_files_norm = _norm_files(old.get('files') or [])
        new_files_norm = _norm_files(new_files)
        if old.get('files') != new_files:
            old['files'] = new_files
            changed = True
        if info.get('title_id') and old.get('title_id') != info['title_id']:
            old['title_id'] = info['title_id']
            changed = True
        if info.get('version'):
            if old.get('version') != info['version']:
                old['version'] = info['version']
                changed = True
        elif old_files_norm != new_files_norm and re.fullmatch(r'v\d+', old.get('version', '')):
            old['version'] = ''
            changed = True
        if changed:
            self.save()
        return old

    def rekey(self, old_id, title_id, game=None):
        """Re-key an untagged entry when a build reports an authoritative 16-char title ID."""
        new_id = _canonical_tid(title_id)
        if not new_id or new_id == old_id:
            return old_id
        changed = False
        if old_id in self.games:
            old_entry = self.games.pop(old_id)
            if new_id in self.games:
                self.games[new_id] = _merge_entries(old_entry, self.games[new_id], new_id)
            else:
                old_entry['id'] = new_id
                old_entry['title_id'] = new_id
                self.games[new_id] = old_entry
            changed = True
        for h in self.history:
            if h.get('id') == old_id:
                h['id'] = new_id
                h['title_id'] = new_id
                changed = True
        new_queue = []
        seen_q = set()
        for q in self.queue:
            if q.get('id') == old_id:
                q['id'] = new_id
                q['title_id'] = new_id
                changed = True
            qid = q.get('id')
            if qid in seen_q:
                changed = True
                continue
            seen_q.add(qid)
            new_queue.append(q)
        self.queue = new_queue
        if game is not None:
            game['id'] = new_id
            game['title_id'] = new_id
        if changed:
            self.save()
        return new_id

    def enqueue(self, game):
        if any(other['id'] == game['id'] for other in self.queue):
            raise ValueError('Already queued. Remove the earlier entry to replace its settings.')
        dest = game['options']['out']
        if dest and any(os.path.normcase(other['options']['out']) == os.path.normcase(dest) for other in self.queue):
            raise ValueError('Another queued game uses that output. Choose a different IPA path.')
        self.queue.append(copy.deepcopy(game))
        self.save()

    def remove_queued(self, game_id, active_id=None):
        if active_id is not None and game_id == active_id:
            raise ValueError('Cannot remove the running build from the queue.')
        idx = next((i for i, item in enumerate(self.queue) if item['id'] == game_id), None)
        if idx is None:
            return False
        self.queue.pop(idx)
        self.save()
        return True

    def move_queued(self, game_id, delta, active_id=None):
        if active_id is not None and game_id == active_id:
            raise ValueError('Cannot move the running build.')
        idx = next((i for i, item in enumerate(self.queue) if item['id'] == game_id), None)
        if idx is None or delta == 0:
            return False
        min_idx = 1 if active_id is not None and self.queue and self.queue[0]['id'] == active_id else 0
        target = idx + delta
        if min_idx and target < min_idx:
            raise ValueError('Cannot move a waiting build ahead of the running build.')
        if target < 0 or target >= len(self.queue):
            return False
        item = self.queue.pop(idx)
        self.queue.insert(target, item)
        self.save()
        return True

    def clear_queue(self, active_id=None):
        kept = [item for item in self.queue if active_id is not None and item['id'] == active_id]
        removed = len(self.queue) - len(kept)
        if removed:
            self.queue = kept
            self.save()
        return removed

    def finish(self, game, status, elapsed, stages, ipa='', queued=False, remove_from_queue=True):
        tid = _canonical_tid(game.get('title_id'))
        if tid and game.get('id') != tid:
            self.rekey(game['id'], tid, game)
        result = dict(status=status, when=time.time(), elapsed=round(elapsed, 2), ipa=ipa)
        current = self.games.get(game['id'])
        if current:
            current.update(result)
            for k in ('name', 'title_id', 'version', 'build', 'cover'):
                if game.get(k): current[k] = game[k]
        self.history.insert(0, copy.deepcopy(dict(game, **result, stages=stages)))
        del self.history[200:]
        if queued and remove_from_queue and self.queue and self.queue[0]['id'] == game['id']:
            self.queue.pop(0)
        self.save()

    def estimate(self, game_id, elapsed):
        samples = [h['elapsed'] for h in self.history if h['id'] == game_id and h['status'] == 'Ready'][:3]
        if not samples: return None
        left = round(sum(samples) / len(samples) - elapsed)
        return left if left > 0 else None


def cover_path(game):
    opts = game.get('options', {})
    for value in (opts.get('icon', ''), game.get('cover')):
        if value and Path(value).is_file(): return Path(value)
    first = Path(game['files'][0])
    folder = first if first.is_dir() else first.parent
    for name in ('cover.jpg', 'cover.png', 'icon.jpg'):
        if (folder / name).is_file(): return folder / name
    return None


def _path_inside(child, parent):
    """Whether child resolves to parent or a path inside parent."""
    if not child or not parent: return False
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except (OSError, ValueError):
        return False


def _entry_present(path):
    """Whether path exists on disk, including as a broken symlink."""
    return path.exists() or path.is_symlink()


def _is_live_sqlite_db(path):
    name = path.name
    if path.suffix == '.db':
        return any(Path(str(path) + ext).exists() for ext in ('-wal', '-shm', '-journal'))
    for ext in ('-wal', '-shm', '-journal'):
        if name.endswith('.db' + ext) and Path(str(path)[:-len(ext)]).exists():
            return True
    return False


def _has_live_sqlite_db(folder):
    for root_dir, _, filenames in os.walk(folder, followlinks=False):
        root_p = Path(root_dir)
        for name in filenames:
            p = root_p / name
            if not p.is_symlink() and _is_live_sqlite_db(p):
                return True
    return False


def _is_safe_dir(folder, allowed_base=None):
    """Ensure folder is an existing non-symlink directory with no symlink traversal under allowed_base."""
    if folder.is_symlink() or not folder.is_dir():
        return False
    try:
        resolved = folder.resolve()
    except OSError:
        return False
    if allowed_base is not None:
        try:
            base_resolved = Path(allowed_base).resolve()
            rel = resolved.relative_to(base_resolved)
        except (OSError, ValueError):
            return False
        cur = base_resolved
        for part in rel.parts:
            cur = cur / part
            if cur.is_symlink():
                return False
    elif resolved != folder.absolute():
        return False
    return True


def _protected_paths(games):
    """Collect resolved paths of original game inputs and finished IPAs that must never be deleted."""
    protected = set()
    for game in games:
        for f in game.get('files', ()):
            if f:
                try: protected.add(Path(f).resolve())
                except OSError: pass
        for out in (game.get('ipa'), game.get('options', {}).get('out')):
            if out:
                try: protected.add(Path(out).resolve())
                except OSError: pass
    return protected


def _game_build_root(game):
    """Return validated <TitleID>_build (or configured work_dir) path for game, or None."""
    tid = game.get('title_id', '')
    if not re.fullmatch('[0-9A-Fa-f]{16}', tid) or not game.get('build') or not game.get('files'):
        return None
    root = Path(game['build'])
    if not root.is_absolute():
        return None
    opts = game.get('options', {}) or {}
    first = Path(game['files'][0]).absolute()
    parent = first.parent
    work_opt = (opts.get('work_dir') or '').strip()
    if work_opt and root == Path(work_opt).absolute():
        return root if _is_safe_dir(root, allowed_base=root.parent) else None
    if root.name.lower() != tid.lower() + '_build':
        return None
    allowed_bases = [parent]
    if root == first:
        allowed_bases.append(first.parent)
    build_root_opt = (opts.get('build_root') or '').strip()
    if build_root_opt:
        br = Path(build_root_opt).absolute()
        allowed_bases.append(br)
        try:
            allowed_bases.append(br.resolve())
        except OSError:
            pass
    if (root == first
            or root.parent in allowed_bases
            or (root.parent.parent == parent and root.parent.name.endswith('_nxw'))):
        if any(_is_safe_dir(root, allowed_base=b) for b in allowed_bases):
            return root
    return None


def _game_staging_dirs(game):
    """Return existing verified *_nxw staging directories associated with game."""
    if not game.get('files'): return []
    parent = Path(game['files'][0]).absolute().parent
    candidates = []
    label = game.get('title_id') or Path(game['files'][0]).stem[:40]
    for tag in (path_hash(game['files'])[:12], (game.get('id') or '')[:12]):
        if tag:
            candidates.append(parent / f'{label}_{tag}_nxw')
    if game.get('build'):
        bparent = Path(game['build']).parent
        if bparent.parent == parent and bparent.name.endswith('_nxw'):
            candidates.append(bparent)
    result, seen = [], set()
    for cand in candidates:
        if cand in seen: continue
        seen.add(cand)
        if _is_safe_dir(cand, allowed_base=parent):
            result.append(cand)
    return result


def _verified_staging_entries(staging_dir, game, protected):
    """Return (verified_files, manifest_path, copies_dict) for a *_nxw staging directory."""
    manifest = staging_dir / '.nxnative-copies.json'
    copies = {}
    if manifest.is_file() and not manifest.is_symlink():
        try:
            loaded = json.loads(manifest.read_text(encoding='utf-8'))
            if isinstance(loaded, dict):
                copies = loaded
        except (OSError, ValueError):
            copies = {}
    sources_by_name = {}
    for f in game.get('files', ()):
        sp = Path(f)
        if sp.is_file() and not sp.is_symlink():
            sources_by_name[sp.name] = sp

    verified = []
    try:
        children = list(staging_dir.iterdir())
    except OSError:
        return [], manifest, copies

    for p in children:
        if p.name == '.nxnative-copies.json' or p.is_symlink() or not p.is_file():
            continue
        if _is_live_sqlite_db(p) or p.suffix.lower() == '.ipa':
            continue
        try:
            p_res = p.resolve()
        except OSError:
            continue
        if p_res in protected:
            continue
        # 1. Recorded copy in .nxnative-copies.json with matching stamp
        rec = copies.get(p.name)
        if isinstance(rec, list) and len(rec) == 2:
            try:
                if rec[1] == _stamp(p):
                    verified.append(p)
                    continue
            except OSError:
                pass
        # 2. Verified hard link to an existing game input
        src = sources_by_name.get(p.name)
        if src is not None:
            try:
                if p_res != src.resolve() and p.samefile(src) and p.stat().st_nlink >= 2:
                    verified.append(p)
            except OSError:
                pass
    return verified, manifest, copies


def _safe_tree_files(folder, allowed_base, protected):
    """Collect regular non-symlink files inside folder, excluding protected paths, IPAs, and live SQLite DBs."""
    if not _is_safe_dir(folder, allowed_base=allowed_base):
        return []
    result = []
    for root_dir, dirnames, filenames in os.walk(folder, topdown=True, followlinks=False):
        root_p = Path(root_dir)
        # Never descend into symlinked directories
        dirnames[:] = [d for d in dirnames if not (root_p / d).is_symlink()]
        for name in filenames:
            p = root_p / name
            if p.is_symlink() or not p.is_file():
                continue
            if p.suffix.lower() == '.ipa' or _is_live_sqlite_db(p):
                continue
            try:
                if p.resolve() in protected:
                    continue
            except OSError:
                continue
            result.append(p)
    return result


def safe_remove_dir(target, allowed_roots, protected_paths=()):
    """Safely remove an allowlisted directory after re-validating symlinks, traversal, protected files, and live DBs."""
    target = Path(target)
    if target.is_symlink() or not target.is_dir():
        raise OSError(f'Refusing to remove non-directory or symlink: {target}')
    resolved = target.resolve()
    allowed_resolved = []
    for root in allowed_roots:
        try: allowed_resolved.append(Path(root).resolve())
        except OSError: pass
    matched_root = next((r for r in allowed_resolved if _path_inside(resolved, r)), None)
    if matched_root is None:
        raise OSError(f'Path is outside allowlisted roots: {target}')
    if not _is_safe_dir(target, allowed_base=matched_root):
        raise OSError(f'Unsafe symlink or path traversal detected: {target}')

    protected = set()
    for p in protected_paths:
        if p:
            try: protected.add(Path(p).resolve())
            except OSError: pass
    for p in protected:
        if _path_inside(p, resolved) or _path_inside(resolved, p):
            raise OSError(f'Refusing to remove {target}: contains or overlaps protected path {p}')

    # Pre-scan for symlinks, live SQLite DBs, and finished IPAs before deleting anything
    for root_dir, dirnames, filenames in os.walk(target, topdown=True, followlinks=False):
        root_p = Path(root_dir)
        for d in dirnames:
            dp = root_p / d
            if dp.is_symlink():
                raise OSError(f'Refusing to remove {target}: contains symlink {dp}')
        for name in filenames:
            fp = root_p / name
            if fp.is_symlink():
                raise OSError(f'Refusing to remove {target}: contains symlink {fp}')
            if _is_live_sqlite_db(fp):
                raise OSError(f'Refusing to remove {target}: live SQLite database {fp}')
            try:
                if fp.resolve() in protected:
                    raise OSError(f'Refusing to remove {target}: contains protected file {fp}')
            except OSError as exc:
                if 'Refusing to remove' in str(exc): raise

    for root_dir, dirnames, filenames in os.walk(target, topdown=False, followlinks=False):
        root_p = Path(root_dir)
        for name in filenames:
            (root_p / name).unlink(missing_ok=True)
        for d in dirnames:
            (root_p / d).rmdir()
    target.rmdir()


def cleanable_build_folder(game):
    """Return game's <TitleID>_build directory when safe to delete (matching scripts/build_ipa_from_nsp.py rules), else None."""
    if not isinstance(game, dict):
        return None
    if game.get('options', {}).get('split'):
        return None
    root = _game_build_root(game)
    if root is None:
        return None
    for f in game.get('files', ()):
        if _path_inside(f, root):
            return None
    for out in (game.get('ipa'), game.get('options', {}).get('out')):
        if _path_inside(out, root):
            return None
    if _entry_present(root / 'run') or _entry_present(root / 'xcode/DmIOS.xcodeproj'):
        return None
    if _has_live_sqlite_db(root):
        return None
    return root


def clean_build_folder(games, target_game):
    """Re-validate target_game against allowlisted rules and safely delete its build folder."""
    folder = cleanable_build_folder(target_game)
    if folder is None:
        raise OSError('Build folder is not eligible for deletion.')
    all_games = list(games) + [target_game]
    protected = _protected_paths(all_games)
    safe_remove_dir(folder, allowed_roots=[folder.parent], protected_paths=protected)
    return folder


def _prune_empty_dirs(folder, stop_at):
    """Remove empty directories from folder down to stop_at (inclusive of stop_at if empty)."""
    stop_res = stop_at.resolve()
    for root_dir, dirnames, filenames in os.walk(folder, topdown=False, followlinks=False):
        root_p = Path(root_dir)
        if root_p.is_symlink():
            continue
        try:
            if not any(root_p.iterdir()):
                root_p.rmdir()
        except OSError:
            pass
    try:
        if stop_at.is_dir() and not stop_at.is_symlink() and stop_at.resolve() == stop_res and not any(stop_at.iterdir()):
            stop_at.rmdir()
    except OSError:
        pass


def cache_groups(games, win=WIN):
    """Allowlisted disposable build artifacts: compiler caches, extract/, nsp/, and verified *_nxw staging copies."""
    def entries(root, relative, pattern):
        folder = root / relative
        if not folder.is_dir() or folder.resolve() != folder.absolute(): return []
        result = []
        for p in folder.iterdir():
            if not re.fullmatch(pattern, p.name) or p.is_symlink() or not p.is_file(): continue
            if _is_live_sqlite_db(p): continue
            result.append(p)
        return result

    protected = _protected_paths(games)
    obj = r'.+-[0-9a-f]{12}\.(?:o|d)'
    yield 'Shared compiler objects', entries(win, 'build/obj', obj)
    yield 'Host Metal libraries', entries(win, 'build/host_msl/cache', r'[0-9a-f]{64}\.metalcache')
    seen_builds, seen_staging = set(), set()
    for game in games:
        root = _game_build_root(game)
        if root is not None and root not in seen_builds:
            seen_builds.add(root)
            yield game['name'] + ' · shaders', entries(root, 'shader/cache', r'cas(?:-[0-9a-f]{12})?\.db')
            for variant in ('ipa', 'ipa-speedfix'):
                yield game['name'] + ' · ' + variant + ' objects', entries(root, variant + '/build/ios/win/obj', obj)
            yield game['name'] + ' · extracted game files', _safe_tree_files(root / 'extract', root, protected)
            yield game['name'] + ' · converted NSPs', _safe_tree_files(root / 'nsp', root, protected)
        for staging_dir in _game_staging_dirs(game):
            if staging_dir in seen_staging: continue
            seen_staging.add(staging_dir)
            staged_files, _, _ = _verified_staging_entries(staging_dir, game, protected)
            yield game['name'] + ' · staged copies', staged_files


def clear_cache(games, selected, win=WIN):
    # Re-enumerate after confirmation. Never accept arbitrary paths from the UI.
    files = set(selected)
    protected = _protected_paths(games)
    for _, allowed in cache_groups(games, win):
        for p in allowed:
            if p in files and not p.is_symlink() and not _is_live_sqlite_db(p):
                try:
                    if p.resolve() in protected:
                        continue
                except OSError:
                    continue
                p.unlink(missing_ok=True)

    # Prune now-empty extract/ and nsp/ directories under allowlisted build folders
    seen_builds, seen_staging = set(), set()
    for game in games:
        root = _game_build_root(game)
        if root is not None and root not in seen_builds:
            seen_builds.add(root)
            for sub_name in ('extract', 'nsp'):
                sub = root / sub_name
                if _is_safe_dir(sub, allowed_base=root) and not _has_live_sqlite_db(sub):
                    _prune_empty_dirs(sub, sub)
        for staging_dir in _game_staging_dirs(game):
            if staging_dir in seen_staging: continue
            seen_staging.add(staging_dir)
            remaining, manifest, copies = _verified_staging_entries(staging_dir, game, protected)
            if manifest.is_file() and not manifest.is_symlink():
                updated = {k: v for k, v in copies.items() if (staging_dir / k).exists()}
                if updated != copies:
                    if updated:
                        save(manifest, updated)
                    else:
                        manifest.unlink(missing_ok=True)
                elif not updated and not remaining:
                    manifest.unlink(missing_ok=True)
            try:
                if staging_dir.is_dir() and not staging_dir.is_symlink() and not any(staging_dir.iterdir()):
                    staging_dir.rmdir()
            except OSError:
                pass
