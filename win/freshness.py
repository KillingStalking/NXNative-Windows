"""Build freshness checks comparing built IPAs against the local checkout.

Mirrors gui/Sources/NxNativeCore/AppFreshness.swift: reads DMSH_CHAIN from
dm/gfx/nvn/dmsh_chain.h and HEAD from git once per refresh, then compares
DMChain and DMCommit stamps from Payload/DmIOS.app/Info.plist inside each IPA.
"""
from dataclasses import dataclass, field
import os
from pathlib import Path
import plistlib
import re
import subprocess
import threading
import zipfile

_CHAIN_RE = re.compile(r'DMSH_CHAIN\s+"([0-9a-fA-F]+)"')
_IPA_STAMP_CACHE = {}
_IPA_CACHE_LOCK = threading.Lock()


def _strip_dirty(commit):
    return commit[:-6] if commit.endswith('+dirty') else commit


def _clean_str(value):
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


@dataclass(frozen=True)
class AppFreshness:
    """Freshness state of a built IPA compared against the current checkout."""
    kind: str
    app_chain: str | None = None
    checkout_chain: str | None = None
    commits: int = 0
    app_commit: str | None = None
    current_commit: str | None = None

    @classmethod
    def current(cls):
        return cls('current')

    @classmethod
    def shaders_stale(cls, app, checkout):
        return cls('shaders_stale', app_chain=app, checkout_chain=checkout)

    @classmethod
    def behind(cls, commits):
        return cls('behind', commits=int(commits))

    @classmethod
    def different_commit(cls, app, current):
        return cls('different_commit', app_commit=app, current_commit=current)

    @classmethod
    def not_in_history(cls, commit):
        return cls('not_in_history', app_commit=commit)

    @classmethod
    def unknown(cls):
        return cls('unknown')

    @property
    def needs_rebuild(self):
        return self.kind == 'shaders_stale'

    @property
    def is_outdated(self):
        return self.kind in ('shaders_stale', 'behind', 'different_commit')

    @property
    def badge(self):
        if self.kind == 'current':
            return 'Current'
        if self.kind == 'shaders_stale':
            return 'Shaders stale'
        if self.kind == 'behind':
            return f'{self.commits} behind'
        if self.kind == 'different_commit':
            return 'Different commit'
        if self.kind == 'not_in_history':
            return 'Other branch'
        return ''

    @property
    def summary(self):
        if self.kind == 'current':
            return 'Up to date with the checkout'
        if self.kind == 'shaders_stale':
            return f'Shaders out of date (built with chain {self.app_chain}, the checkout has {self.checkout_chain}): rebuild'
        if self.kind == 'behind':
            plural = '' if self.commits == 1 else 's'
            return f'Built {self.commits} commit{plural} behind the checkout'
        if self.kind == 'different_commit':
            return f'Built from {self.app_commit} (bundled version is {self.current_commit}): rebuild to update'
        if self.kind == 'not_in_history':
            return f"Built from {self.app_commit}, which is not in the checkout's current branch: switch to that branch before rebuilding"
        return 'No build stamps to compare'


def system_git(repo_root):
    """Return a callable running git in repo_root -> (returncode, stdout) or None on error."""
    repo = str(repo_root)
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

    def run(args):
        try:
            proc = subprocess.run(
                ['git', '-C', repo, *args],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                stdin=subprocess.DEVNULL,
                timeout=5,
                creationflags=flags,
            )
            return proc.returncode, proc.stdout
        except (OSError, subprocess.SubprocessError):
            return None

    return run


@dataclass(frozen=True)
class CheckoutState:
    """The checkout's shader chain and HEAD commit, read once per Library refresh."""
    chain: str | None
    head: str | None
    has_git_history: bool = True
    _git: object = field(default=None, repr=False, compare=False)

    @classmethod
    def read(cls, repo_root, git=None):
        root = Path(repo_root)
        chain = None
        try:
            text = (root / 'dm/gfx/nvn/dmsh_chain.h').read_text(encoding='utf-8')
            match = _CHAIN_RE.search(text)
            if match:
                chain = match.group(1) or None
        except OSError:
            pass

        runner = git if git is not None else system_git(root)
        git_head = None
        if runner is not None:
            res = runner(['rev-parse', '--short=12', 'HEAD'])
            if res is not None and res[0] == 0:
                git_head = _clean_str(res[1])
        if git_head:
            return cls(chain=chain, head=git_head, has_git_history=True, _git=runner)

        try:
            bundled = _clean_str((root / '.nxnative-commit').read_text(encoding='utf-8'))
        except OSError:
            bundled = None
        if bundled:
            return cls(chain=chain, head=bundled, has_git_history=False, _git=runner)

        return cls(chain=chain, head=None, has_git_history=False, _git=runner)

    def freshness(self, app_chain, app_commit, git=None):
        """Compare an IPA's DMChain and DMCommit stamps against this checkout."""
        app_chain = _clean_str(app_chain)
        app_commit = _clean_str(app_commit)
        runner = git if git is not None else self._git

        if not self.has_git_history:
            if app_chain and self.chain and app_chain != self.chain:
                return AppFreshness.shaders_stale(app_chain, self.chain)
            if self.head and app_commit:
                clean_head = _strip_dirty(self.head)
                clean_app = _strip_dirty(app_commit)
                if clean_head.startswith(clean_app) or clean_app.startswith(clean_head):
                    return AppFreshness.current()
                return AppFreshness.different_commit(clean_app, clean_head)
            return AppFreshness.current() if (app_chain and self.chain) else AppFreshness.unknown()

        relation = self._commit_relation(app_commit, runner)
        if relation is not None and relation.kind == 'not_in_history':
            return relation
        if app_chain and self.chain and app_chain != self.chain:
            return AppFreshness.shaders_stale(app_chain, self.chain)
        if relation is None:
            return AppFreshness.current() if (app_chain and self.chain) else AppFreshness.unknown()
        return relation

    def _commit_relation(self, app_commit, runner):
        if not self.head or not app_commit:
            return None
        clean_head = _strip_dirty(self.head)
        commit = _strip_dirty(app_commit)
        if clean_head.startswith(commit) or commit.startswith(clean_head):
            return AppFreshness.current()
        if runner is None:
            return AppFreshness.unknown()
        ancestor = runner(['merge-base', '--is-ancestor', commit, 'HEAD'])
        if ancestor is None:
            return AppFreshness.unknown()
        if ancestor[0] != 0:
            return AppFreshness.not_in_history(commit)
        count = runner(['rev-list', '--count', f'{commit}..HEAD'])
        if count is None or count[0] != 0:
            return AppFreshness.unknown()
        try:
            n = int(count[1].strip())
        except ValueError:
            return AppFreshness.unknown()
        return AppFreshness.current() if n == 0 else AppFreshness.behind(n)


def _find_info_plist(zf):
    default = 'Payload/DmIOS.app/Info.plist'
    names = zf.namelist()
    if default in names:
        return default
    for name in names:
        parts = name.split('/')
        if len(parts) == 3 and parts[0] == 'Payload' and parts[1].endswith('.app') and parts[2] == 'Info.plist':
            return name
    return None


def read_ipa_stamps(ipa_path):
    """Read (DMChain, DMCommit) from an IPA's Info.plist, cached by mtime_ns and size."""
    if not ipa_path:
        return None, None
    path = Path(ipa_path)
    cache_key = os.path.normcase(os.path.abspath(str(path)))
    try:
        st = path.stat()
    except OSError:
        with _IPA_CACHE_LOCK:
            _IPA_STAMP_CACHE.pop(cache_key, None)
        return None, None

    sig = (st.st_mtime_ns, st.st_size)
    with _IPA_CACHE_LOCK:
        cached = _IPA_STAMP_CACHE.get(cache_key)
        if cached is not None and cached[0] == sig:
            return cached[1]

    stamps = (None, None)
    try:
        with zipfile.ZipFile(path, 'r') as zf:
            plist_name = _find_info_plist(zf)
            if plist_name:
                pl = plistlib.loads(zf.read(plist_name))
                if isinstance(pl, dict):
                    stamps = (_clean_str(pl.get('DMChain')), _clean_str(pl.get('DMCommit')))
    except (OSError, zipfile.BadZipFile, KeyError, plistlib.InvalidFileException, ValueError):
        stamps = (None, None)

    with _IPA_CACHE_LOCK:
        _IPA_STAMP_CACHE[cache_key] = (sig, stamps)
    return stamps


def clear_cache():
    """Clear the cached IPA stamp table."""
    with _IPA_CACHE_LOCK:
        _IPA_STAMP_CACHE.clear()
