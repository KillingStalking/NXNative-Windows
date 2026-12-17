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

WIN = Path(__file__).resolve().parent
ROOT = WIN.parent
EXTENSIONS = ('.nsp', '.xci', '.nsz', '.xcz', '.nup')
SKIP_DIR_SUFFIXES = ('_nxw', '_build')
SKIP_DIR_NAMES = frozenset({'mods'})
TITLE_ID_RE = re.compile(r'\[([0-9a-fA-F]{16})\]')
PACKAGE_EXTENSIONS = ('.nsp', '.xci', '.nsz', '.xcz')
GLOBAL_DEFAULTS = dict(lang='Auto', pso_ios_min='Auto', show_fps=True, split=False,
                       iml=True, out='', achievements=True, mods_enabled=True,
                       build_root='', shader_files=False)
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


def identify(files, root=ROOT):
    """Prefer the base title, even when an update or DLC was selected first."""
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


def assess_compatibility(files, split=False, root=ROOT):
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


def key(files):
    # Keep different copies and editions separate. Do not key by the display name.
    paths = sorted(os.path.normcase(os.path.abspath(f)) for f in files)
    return hashlib.sha256('\0'.join(paths).encode()).hexdigest()[:24]


def selection(files, prefs):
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
    return dict(id=key(files), files=files, **identify(files),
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


def discover(directories, max_depth=3, prefs=None, is_cancelled=None):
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
    dst = parent / f'{label}_{info["id"][:12]}_nxw'
    dst.mkdir(exist_ok=True)
    if dst.resolve() != dst or inputs(dst) - {dst / f.name for f in files}:
        raise OSError(f'Unexpected files or redirect in {dst}. Move the folder before building.')
    manifest = dst / '.nxnative-copies.json'
    try:
        copies = json.loads(manifest.read_text(encoding='utf-8'))
    except FileNotFoundError:
        copies = {}
    def stamp(path):
        stat = path.stat()
        return [str(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]
    copied = []
    for source in files:
        target = dst / source.name
        if target.is_symlink(): raise OSError(f'Unexpected link at {target}')
        if target.exists():
            if target.samefile(source): continue
            previous = copies.get(source.name)
            if not previous or previous[1] != stamp(target):
                raise OSError(f'Cannot replace an unrelated file at {target}')
            if previous[0] == stamp(source): continue
        else:
            try:
                os.link(source, target)
                continue
            except OSError: pass
        with tempfile.NamedTemporaryFile(dir=dst, delete=False) as f:
            tmp = Path(f.name)
        try:
            before = stamp(source)
            shutil.copy2(source, tmp)
            if stamp(source) != before: raise OSError(f'File changed during copy at {source}')
            tmp.replace(target)
            copies[source.name] = [before, stamp(target)]
            save(manifest, copies)
            copied.append(source.name)
        finally:
            tmp.unlink(missing_ok=True)
    return dst, copied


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

    def save(self):
        save(self.path, dict(games=self.games, queue=self.queue, history=self.history))

    def remember(self, game):
        old = self.games.get(game['id'])
        if old:
            for k in ('title_id', 'name', 'version', 'cover', 'build', 'status', 'ipa', 'elapsed', 'when'):
                if k in old: game[k] = old[k]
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


def cache_groups(games, win=WIN):
    """Only direct generated files. No directory removal, links, game inputs or live databases."""
    def entries(root, relative, pattern):
        folder = root / relative
        if not folder.is_dir() or folder.resolve() != folder.absolute(): return []
        result = []
        for p in folder.iterdir():
            if not re.fullmatch(pattern, p.name) or p.is_symlink() or not p.is_file(): continue
            if p.suffix == '.db' and any(Path(str(p) + ext).exists() for ext in ('-wal', '-shm', '-journal')): continue
            result.append(p)
        return result

    obj = r'.+-[0-9a-f]{12}\.(?:o|d)'
    yield 'Shared compiler objects', entries(win, 'build/obj', obj)
    yield 'Host Metal libraries', entries(win, 'build/host_msl/cache', r'[0-9a-f]{64}\.metalcache')
    seen = set()
    for game in games:
        tid = game.get('title_id', '')
        if not re.fullmatch('[0-9A-Fa-f]{16}', tid) or not game.get('build'): continue
        root = Path(game['build'])
        if not root.is_absolute() or root in seen: continue
        opts = game.get('options', {})
        first = Path(game['files'][0]).absolute()
        parent = first.parent
        allowed = False
        work_opt = (opts.get('work_dir') or '').strip()
        if work_opt and root == Path(work_opt).absolute():
            allowed = True
        elif root.name.lower() == tid.lower() + '_build':
            allowed_parents = {parent, first}
            build_root_opt = (opts.get('build_root') or '').strip()
            if build_root_opt:
                allowed_parents.add(Path(build_root_opt).absolute())
                try:
                    allowed_parents.add(Path(build_root_opt).resolve())
                except OSError:
                    pass
            if (root == first
                    or root.parent in allowed_parents
                    or (root.parent.parent == parent and root.parent.name.endswith('_nxw'))):
                allowed = True
        if not allowed: continue
        seen.add(root)
        yield game['name'] + ' · shaders', entries(root, 'shader/cache', r'cas(?:-[0-9a-f]{12})?\.db')
        for variant in ('ipa', 'ipa-speedfix'):
            yield game['name'] + ' · ' + variant + ' objects', entries(root, variant + '/build/ios/win/obj', obj)


def clear_cache(games, selected, win=WIN):
    # Re-enumerate after confirmation. Never accept arbitrary paths from the UI.
    files = set(selected)
    for _, allowed in cache_groups(games, win):
        for p in allowed:
            if p in files: p.unlink(missing_ok=True)
