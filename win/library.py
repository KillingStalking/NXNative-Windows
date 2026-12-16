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
PACKAGE_EXTENSIONS = ('.nsp', '.xci', '.nsz', '.xcz')
DEFAULTS = dict(app_name='', lang='Auto', bundle_id='', icon='', mods_dir='', pso_ios_min='Auto',
                show_fps=True, split=False, iml=True, out='', achievements=True, mods_enabled=True,
                build_root='', work_dir='', shader_files=False, aoc_dir='', program='', package='')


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


def identify(files):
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
                options={k: prefs.get(k, v) for k, v in DEFAULTS.items()})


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
