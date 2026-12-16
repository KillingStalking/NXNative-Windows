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
DEFAULTS = dict(app_name='', lang='Auto', bundle_id='', icon='', mods_dir='', pso_ios_min='Auto',
                show_fps=True, split=False, iml=True, out='', achievements=True, mods_enabled=True,
                delete_extracted=False)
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
        if not p.is_file():
            raise FileNotFoundError(f'Game file not found: {p}')
        input_bytes += p.stat().st_size

    build_dir = Path(files[0]).resolve().parent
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


def identify(files):
    """Prefer the base title, even when an update or DLC was selected first."""
    ids = [m[1].upper() for f in files if (m := re.search(r'\[([0-9a-fA-F]{16})\]', Path(f).name))]
    tid = next((i for i in ids if i.endswith('000')), '')
    if not tid and ids:
        tid = next((i[:-3] + '000' for i in ids if i.endswith('800')), ids[0])
    stem = Path(files[0]).stem
    name = re.split(r'\s*\[(?:[0-9a-fA-F]{16}|v\d+)\]', stem)[0].strip() or stem
    version = max((int(v) for f in files for v in re.findall(r'\[v(\d+)\]', Path(f).name, re.I)), default=None)
    if tid:
        try:
            for row in (ROOT / 'dm/games' / tid / 'game.tsv').read_text(encoding='utf-8').splitlines():
                if row.startswith('name\t'):
                    name = row.split('\t', 1)[1]
                    break
        except OSError:
            pass
    return dict(title_id=tid, name=name, version=f'v{version}' if version is not None else '')


def key(files):
    # Keep different copies and editions separate. Do not key by the display name.
    paths = sorted(os.path.normcase(os.path.abspath(f)) for f in files)
    return hashlib.sha256('\0'.join(paths).encode()).hexdigest()[:24]


def selection(files, prefs):
    files = list(map(str, files))
    if not files or any(Path(f).suffix.lower() not in EXTENSIONS for f in files):
        raise ValueError('Choose a game file first.')
    if any(f.lower().endswith('.nup') for f in files) and len(files) != 1:
        raise ValueError('Add each NUP as a separate game.')
    if len({Path(f).name.casefold() for f in files}) != len(files):
        raise ValueError('Two selected files have the same name. Select only one copy.')
    if len({m[1].upper() for f in files if (m := re.search(r'\[([0-9a-fA-F]{13}000)\]', Path(f).name))}) > 1:
        raise ValueError('Add each base game separately, together with its own update and DLC.')
    return dict(id=key(files), files=files, **identify(files),
                options={k: prefs.get(k, v) for k, v in DEFAULTS.items()})


def stage_folder(files):
    """Keep distinct selections and extraction caches separate. Never remove game inputs."""
    files = [Path(f).resolve() for f in files]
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

    def enqueue(self, game):
        if any(other['id'] == game['id'] for other in self.queue):
            raise ValueError('Already queued. Remove the earlier entry to replace its settings.')
        dest = game['options']['out']
        if dest and any(os.path.normcase(other['options']['out']) == os.path.normcase(dest) for other in self.queue):
            raise ValueError('Another queued game uses that output. Choose a different IPA path.')
        self.queue.append(copy.deepcopy(game))
        self.save()

    def finish(self, game, status, elapsed, stages, ipa='', queued=False):
        result = dict(status=status, when=time.time(), elapsed=round(elapsed, 2), ipa=ipa)
        current = self.games.get(game['id'])
        if current:
            current.update(result)
            for k in ('name', 'title_id', 'version', 'build', 'cover'):
                if game.get(k): current[k] = game[k]
        self.history.insert(0, copy.deepcopy(dict(game, **result, stages=stages)))
        del self.history[200:]
        if queued and self.queue and self.queue[0]['id'] == game['id']:
            self.queue.pop(0)
        self.save()

    def estimate(self, game_id, elapsed):
        samples = [h['elapsed'] for h in self.history if h['id'] == game_id and h['status'] == 'Ready'][:3]
        if not samples: return None
        left = round(sum(samples) / len(samples) - elapsed)
        return left if left > 0 else None


def cover_path(game):
    for value in (game['options']['icon'], game.get('cover')):
        if value and Path(value).is_file(): return Path(value)
    folder = Path(game['files'][0]).parent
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
    """Return validated <TitleID>_build path for game, or None."""
    tid = game.get('title_id', '')
    if not re.fullmatch('[0-9A-Fa-f]{16}', tid) or not game.get('build') or not game.get('files'):
        return None
    root = Path(game['build'])
    parent = Path(game['files'][0]).absolute().parent
    if not root.is_absolute() or root.name.lower() != tid.lower() + '_build':
        return None
    if root.parent != parent and not (root.parent.parent == parent and root.parent.name.endswith('_nxw')):
        return None
    if not _is_safe_dir(root, allowed_base=parent):
        return None
    return root


def _game_staging_dirs(game):
    """Return existing verified *_nxw staging directories associated with game."""
    if not game.get('files'): return []
    parent = Path(game['files'][0]).absolute().parent
    candidates = []
    if game.get('id'):
        label = game.get('title_id') or Path(game['files'][0]).stem[:40]
        candidates.append(parent / f'{label}_{game["id"][:12]}_nxw')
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
