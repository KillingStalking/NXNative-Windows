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
                show_fps=True, split=False, iml=True, out='', achievements=True, mods_enabled=True)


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


def _canonical_tid(value):
    tid = (value or '').strip().upper()
    return tid if re.fullmatch(r'[0-9A-F]{16}', tid) else ''


def identify(files):
    """Prefer the base title, even when an update or DLC was selected first."""
    if not files:
        return dict(title_id='', name='', version='')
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


def path_hash(files):
    """Stable 24-char digest of sorted normalized absolute file paths."""
    paths = sorted(os.path.normcase(os.path.abspath(f)) for f in files)
    return hashlib.sha256('\0'.join(paths).encode()).hexdigest()[:24]


def key(files, title_id=None):
    """Resolve canonical library key from 16-char base title ID, falling back to 24-char path hash."""
    tid = _canonical_tid(title_id) if title_id is not None else (_canonical_tid(identify(files)['title_id']) if files else '')
    return tid or path_hash(files)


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
    info = identify(files)
    return dict(id=key(files, info['title_id']), files=files, **info,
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
    dst = parent / f'{label}_{path_hash(files)[:12]}_nxw'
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

    def finish(self, game, status, elapsed, stages, ipa='', queued=False):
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
        parent = Path(game['files'][0]).absolute().parent
        if not root.is_absolute() or root.name.lower() != tid.lower() + '_build' or root in seen: continue
        if root.parent != parent and not (root.parent.parent == parent and root.parent.name.endswith('_nxw')): continue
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
