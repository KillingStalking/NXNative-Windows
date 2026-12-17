"""Check the Windows fork for stable releases or source updates, and perform SHA-256 verified in-place updates."""
import argparse
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from typing import Literal
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FORK = 'chillsam0/NXNative-Windows'
WEB = 'https://github.com/' + FORK
RELEASES_URL = WEB + '/releases'
API = 'https://api.github.com/repos/' + FORK
TAG = re.compile(r'win-v(\d+)\.(\d+)\.(\d+)')
SHA256_RE = re.compile(r'^[0-9a-fA-F]{64}$')
ALLOWED_HOSTS = frozenset({
    'api.github.com',
    'github.com',
    'objects.githubusercontent.com',
    'release-assets.githubusercontent.com',
    'github-releases.githubusercontent.com',
    'codeload.github.com',
})
Status = Literal['available', 'current', 'unknown', 'error']


class UpdateError(RuntimeError):
    """Raised when an update check, download, verification, staging, or swap fails."""


@dataclass
class UpdateInfo:
    kind: str                  # 'release', 'git', or 'unknown'
    installed: str
    latest: str
    update_available: bool
    message: str
    web_url: str
    zip_url: str = ''
    zip_name: str = ''
    zip_size: int | None = None
    sha256_url: str = ''
    sha256_name: str = ''
    can_self_update: bool = False
    self_update_reason: str = ''


@dataclass(frozen=True)
class UpdateResult:
    status: Status
    message: str
    url: str = ''
    local: str = ''
    info: UpdateInfo | None = field(default=None, compare=False)


def version(tag):
    match = TAG.fullmatch(tag or '')
    if match:
        return tuple(map(int, match.groups()))
    return None


def is_allowed_url(url):
    """Return True iff url uses HTTPS on a trusted GitHub host."""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if parsed.scheme.lower() != 'https':
        return False
    host = (parsed.hostname or '').lower()
    if not host:
        return False
    if host in ALLOWED_HOSTS:
        return True
    return host.endswith('.githubusercontent.com')


def validate_https_url(url):
    if not is_allowed_url(url):
        raise UpdateError(f'Untrusted or non-HTTPS update URL rejected: {url}')
    return url


class _HttpsRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        validate_https_url(target)
        return super().redirect_request(req, fp, code, msg, headers, target)


def _opener():
    return urllib.request.build_opener(_HttpsRedirectHandler())


def fetch(endpoint):
    url = validate_https_url(API + '/' + endpoint.lstrip('/'))
    request = urllib.request.Request(
        url,
        headers={'User-Agent': 'NXNative-Windows', 'Accept': 'application/vnd.github+json'},
    )
    with _opener().open(request, timeout=8) as response:
        validate_https_url(response.geturl())
        return json.load(response)


def installed(root=None):
    base = Path(root) if root is not None else ROOT
    stamp = base / 'win/VERSION'
    if stamp.is_file():
        return stamp.read_text(encoding='ascii', errors='replace').strip()
    try:
        return subprocess.check_output(
            ['git', 'rev-parse', 'HEAD'],
            cwd=base,
            timeout=5,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def describe_local(local=None):
    raw = installed() if local is None else local
    if version(raw):
        return f'Release {raw}'
    if re.fullmatch('[a-f0-9]{40}', raw):
        return f'Git checkout ({raw[:8]})'
    return 'Source ZIP (no version stamp)'


def _error_message(exc, is_git=False):
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 403:
            return 'GitHub API rate limit reached. Try again later or open the releases page.'
        if exc.code == 404:
            if is_git:
                return 'This local commit was not found on the Windows fork. Open the releases page to check manually.'
            return 'Update information could not be found on GitHub. Open the releases page to check manually.'
        return f'GitHub returned HTTP {exc.code} while checking for updates. Try again later or open the releases page.'
    if isinstance(exc, TimeoutError):
        return 'The update check timed out. Check your internet connection and try again, or open the releases page.'
    if isinstance(exc, urllib.error.URLError):
        if isinstance(exc.reason, TimeoutError):
            return 'The update check timed out. Check your internet connection and try again, or open the releases page.'
        return 'Could not connect to GitHub to check for updates. Check your internet connection and try again.'
    return 'Received an unexpected response while checking for updates. Try again later or open the releases page.'


def _dir_writable(path):
    try:
        path = Path(path)
        if not path.is_dir():
            return False
        probe = path / f'.nxnative-write-test-{uuid.uuid4().hex}'
        probe.write_bytes(b'')
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def can_replace_in_place(root=None):
    """Return (ok, reason) indicating whether root is a writable packaged release."""
    base = Path(root).resolve() if root is not None else ROOT.resolve()
    if (base / '.git').exists():
        return False, 'This installation is a Git checkout. Pull updates with git or open the GitHub comparison page.'
    stamp = base / 'win/VERSION'
    if not stamp.is_file():
        return False, 'This installation has no packaged win/VERSION file. Update manually from the release page.'
    tag = stamp.read_text(encoding='ascii', errors='replace').strip()
    if not version(tag):
        return False, f'Unrecognized packaged version tag "{tag}". Update manually from the release page.'
    if not _dir_writable(base) or not _dir_writable(base.parent):
        return False, f'"{base}" or its parent folder is not writable. Update manually from the release page.'
    return True, ''


def _release_assets(release, tag):
    expected_zip = f'NXNative-{tag}.zip'
    expected_sha = f'NXNative-{tag}.zip.sha256'
    zip_url = sha_url = ''
    zip_size = None
    for asset in release.get('assets') or ():
        name = asset.get('name') or ''
        url = asset.get('browser_download_url') or ''
        if name == expected_zip and is_allowed_url(url):
            zip_url = url
            size = asset.get('size')
            zip_size = int(size) if isinstance(size, int) and size > 0 else None
        elif name == expected_sha and is_allowed_url(url):
            sha_url = url
    return expected_zip, zip_url, zip_size, expected_sha, sha_url


def check_detailed(root=None):
    """Check for updates and return an UpdateInfo with release asset URLs and self-update eligibility."""
    base = Path(root).resolve() if root is not None else ROOT.resolve()
    local = installed(base)
    local_v = version(local)
    if local_v is not None:
        releases = [
            r for r in fetch('releases?per_page=100')
            if isinstance(r, dict)
            and not r.get('draft')
            and not r.get('prerelease')
            and version(r.get('tag_name', '')) is not None
        ]
        latest_rel = max(releases, key=lambda r: version(r['tag_name']) or (), default=None)
        latest = latest_rel['tag_name'] if latest_rel else local
        latest_v = version(latest)
        if latest_rel and latest_v is not None and latest_v > local_v:
            zip_name, zip_url, zip_size, sha_name, sha_url = _release_assets(latest_rel, latest)
            can_replace, reason = can_replace_in_place(base)
            if can_replace and (not zip_url or not sha_url):
                can_replace = False
                reason = f'Release {latest} is missing its ZIP or .sha256 asset. Update manually from the release page.'
            return UpdateInfo(
                kind='release',
                installed=local,
                latest=latest,
                update_available=True,
                message=f'{latest} is available. You have {local}.',
                web_url=WEB + '/releases/tag/' + latest,
                zip_url=zip_url,
                zip_name=zip_name,
                zip_size=zip_size,
                sha256_url=sha_url,
                sha256_name=sha_name,
                can_self_update=can_replace,
                self_update_reason=reason,
            )
        return UpdateInfo(
            kind='release',
            installed=local,
            latest=local,
            update_available=False,
            message=f'{local} is current.',
            web_url='',
        )
    if re.fullmatch(r'[a-f0-9]{40}', local):
        result = fetch('compare/' + local + '...main?per_page=1')
        ahead = int(result.get('ahead_by', 0))
        if ahead:
            return UpdateInfo(
                kind='git',
                installed=local,
                latest='main',
                update_available=True,
                message=f'The fork has {ahead} new commit(s) since {local[:8]}.',
                web_url=WEB + '/compare/' + local + '...main',
                can_self_update=False,
                self_update_reason='This installation is a Git checkout. Pull updates with git or open the comparison page.',
            )
        return UpdateInfo(
            kind='git',
            installed=local,
            latest='main',
            update_available=False,
            message=f'No new fork commits since {local[:8]}.',
            web_url='',
        )
    return UpdateInfo(
        kind='unknown',
        installed=local,
        latest='',
        update_available=False,
        message='This build has no version information.',
        web_url=WEB + '/releases',
        can_self_update=False,
        self_update_reason='This build has no packaged win/VERSION tag.',
    )


def check():
    """Check for updates and return an UpdateResult (with detailed UpdateInfo attached when available)."""
    local = installed()
    label = describe_local(local)
    is_release = bool(version(local))
    is_git = not is_release and bool(re.fullmatch('[a-f0-9]{40}', local))
    if not is_release and not is_git:
        return UpdateResult(
            'unknown',
            'This build has no version stamp (for example, a GitHub source ZIP). Open the releases page to check for newer builds.',
            RELEASES_URL,
            label,
        )
    try:
        info = check_detailed()
        if info.update_available:
            return UpdateResult('available', info.message, info.web_url, label, info=info)
        return UpdateResult('current', info.message, '', label, info=info)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError, UpdateError) as exc:
        return UpdateResult('error', _error_message(exc, is_git=is_git), RELEASES_URL, label)


def parse_sha256(text, expected_filename=None):
    """Parse a standard sha256sum file and return the lowercase 64-char hex digest."""
    for raw in (text or '').splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        parts = line.split(None, 1)
        digest = parts[0].strip()
        if not SHA256_RE.fullmatch(digest):
            raise UpdateError('Invalid SHA-256 checksum format in release asset.')
        if len(parts) == 2 and expected_filename:
            listed = parts[1].strip().lstrip('*')
            if Path(listed).name != expected_filename:
                raise UpdateError(f'Checksum file references "{listed}", expected "{expected_filename}".')
        return digest.lower()
    raise UpdateError('Release SHA-256 checksum file is empty.')


def sha256_file(path):
    """Compute streaming SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest().lower()


def download_file(url, dest, progress=None, timeout=60, expected_size=None):
    """Download an HTTPS URL on a trusted host to dest with optional progress(done, total)."""
    validate_https_url(url)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={'User-Agent': 'NXNative-Windows'})
    tmp = dest.with_name(dest.name + '.part')
    try:
        with _opener().open(request, timeout=timeout) as response:
            validate_https_url(response.geturl())
            hdr_len = response.headers.get('Content-Length')
            total = int(hdr_len) if hdr_len and hdr_len.isdigit() else expected_size
            done = 0
            with open(tmp, 'wb') as out:
                while chunk := response.read(65536):
                    out.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
        tmp.replace(dest)
        return dest
    except Exception:
        tmp.unlink(missing_ok=True)
        dest.unlink(missing_ok=True)
        raise


def download_and_verify(info, work_dir, progress=None):
    """Download the release .sha256 and .zip assets, verify SHA-256, and return the ZIP path."""
    if not info.zip_url or not info.sha256_url:
        raise UpdateError('Release is missing a required ZIP or SHA-256 checksum URL.')
    validate_https_url(info.zip_url)
    validate_https_url(info.sha256_url)
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    zip_name = Path(info.zip_name or f'NXNative-{info.latest}.zip').name
    sha_name = Path(info.sha256_name or f'{zip_name}.sha256').name
    sha_path = work / sha_name
    zip_path = work / zip_name
    try:
        download_file(info.sha256_url, sha_path, timeout=30)
        expected = parse_sha256(sha_path.read_text(encoding='utf-8', errors='replace'), expected_filename=zip_name)
        download_file(info.zip_url, zip_path, progress=progress, timeout=300, expected_size=info.zip_size)
        actual = sha256_file(zip_path)
        if not hmac.compare_digest(actual, expected):
            raise UpdateError(f'SHA-256 checksum mismatch for {zip_name} (expected {expected[:16]}…, got {actual[:16]}…).')
        return zip_path
    except Exception:
        zip_path.unlink(missing_ok=True)
        sha_path.unlink(missing_ok=True)
        raise


def _safe_zip_member(staged_root, rel_path):
    if not rel_path or '\x00' in rel_path or '\\' in rel_path or rel_path.startswith('/'):
        return None
    pp, pw = PurePosixPath(rel_path), PureWindowsPath(rel_path)
    if not pp.parts or '..' in pp.parts or '..' in pw.parts:
        return None
    if pp.is_absolute() or pp.root or pw.is_absolute() or pw.drive or pw.root:
        return None
    root = staged_root.resolve()
    candidate = (root / pp).resolve()
    if candidate == root or not candidate.is_relative_to(root):
        return None
    return candidate


def stage_archive(zip_path, expected_tag, install_root=None):
    """Safely extract zip_path to a sibling staging directory and validate win/VERSION == expected_tag."""
    if not version(expected_tag):
        raise UpdateError(f'Invalid target version tag: {expected_tag}')
    base = Path(install_root).resolve() if install_root is not None else ROOT.resolve()
    staged = base.parent / f'.nxnative-update-{uuid.uuid4().hex}'
    staged.mkdir(parents=True, exist_ok=False)
    try:
        with zipfile.ZipFile(zip_path, 'r') as zf:
            infos = zf.infolist()
            if not infos:
                raise UpdateError('Release archive is empty.')
            # Detect single top-level wrapper folder (e.g. NXNative-win-v2.x.y/)
            top_dirs = {PurePosixPath(i.filename).parts[0] for i in infos if PurePosixPath(i.filename).parts}
            strip_prefix = next(iter(top_dirs)) if len(top_dirs) == 1 and all(
                len(PurePosixPath(i.filename).parts) > 1 or i.is_dir() for i in infos
            ) else None

            for member in infos:
                mode = (member.external_attr >> 16) & 0o170000
                if mode == stat.S_IFLNK:
                    raise UpdateError(f'Release archive contains unsupported symlink: {member.filename}')
                parts = PurePosixPath(member.filename).parts
                if strip_prefix and parts and parts[0] == strip_prefix:
                    parts = parts[1:]
                if not parts:
                    continue
                rel = '/'.join(parts)
                dst = _safe_zip_member(staged, rel)
                if dst is None:
                    raise UpdateError(f'Release archive contains unsafe path: {member.filename}')
                if member.is_dir():
                    dst.mkdir(parents=True, exist_ok=True)
                else:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member, 'r') as src, open(dst, 'wb') as out:
                        shutil.copyfileobj(src, out)

        version_file = staged / 'win' / 'VERSION'
        if not version_file.is_file():
            raise UpdateError('Staged release is missing win/VERSION.')
        actual_tag = version_file.read_text(encoding='ascii', errors='replace').strip()
        if actual_tag != expected_tag:
            raise UpdateError(f'Staged win/VERSION "{actual_tag}" does not match target "{expected_tag}".')
        for required in ('Build-IPA-GUI.bat', 'win/gui.pyw'):
            if not (staged / required).is_file():
                raise UpdateError(f'Staged release is missing required file: {required}')
        return staged
    except Exception:
        shutil.rmtree(staged, ignore_errors=True)
        raise


def migrate_user_files(install_root=None, state_dir=None):
    """Migrate legacy win/toolchain.json, win/sdk/out, and win/gui_settings.json to %LOCALAPPDATA%\\NXNative."""
    base = Path(install_root).resolve() if install_root is not None else ROOT.resolve()
    if state_dir is None:
        local_app = os.environ.get('LOCALAPPDATA')
        if not local_app:
            return []
        state = Path(local_app) / 'NXNative'
    else:
        state = Path(state_dir)
    migrated = []
    state.mkdir(parents=True, exist_ok=True)

    # 1. Migrate legacy win/sdk/out/*.sdk -> <state>/sdk/
    legacy_sdk_dir = base / 'win' / 'sdk' / 'out'
    target_sdk_dir = state / 'sdk'
    sdk_relocations = {}
    if legacy_sdk_dir.is_dir():
        for entry in sorted(legacy_sdk_dir.iterdir()):
            if entry.is_dir() and entry.suffix == '.sdk':
                dst = target_sdk_dir / entry.name
                if not dst.exists():
                    target_sdk_dir.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(entry), str(dst))
                    migrated.append(str(dst))
                sdk_relocations[str(entry.resolve())] = str(dst.resolve())

    # 2. Migrate legacy win/toolchain.json -> <state>/toolchain.json (without clobbering existing persistent keys)
    legacy_cfg = base / 'win' / 'toolchain.json'
    target_cfg = state / 'toolchain.json'
    if legacy_cfg.is_file():
        try:
            legacy_data = json.loads(legacy_cfg.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            legacy_data = {}
        if isinstance(legacy_data, dict):
            existing = {}
            if target_cfg.is_file():
                try:
                    existing = json.loads(target_cfg.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    existing = {}
            merged = dict(legacy_data)
            merged.update(existing)
            # Rewrite ios_sdk if it pointed inside the old release's win/sdk/out
            ios_val = merged.get('ios_sdk')
            if isinstance(ios_val, str) and ios_val:
                resolved_ios = str(Path(ios_val).resolve())
                if resolved_ios in sdk_relocations:
                    merged['ios_sdk'] = sdk_relocations[resolved_ios]
            with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=state, delete=False) as f:
                tmp = Path(f.name)
                json.dump(merged, f, ensure_ascii=False, indent=2)
                f.write('\n')
            tmp.replace(target_cfg)
            migrated.append(str(target_cfg))

    # 3. Migrate legacy win/gui_settings.json -> <state>/settings.json
    legacy_settings = base / 'win' / 'gui_settings.json'
    target_settings = state / 'settings.json'
    if legacy_settings.is_file() and not target_settings.exists():
        shutil.copy2(legacy_settings, target_settings)
        migrated.append(str(target_settings))

    return migrated


def _pid_alive(pid):
    if pid <= 0:
        return False
    if os.name == 'nt':
        try:
            import ctypes
            windll = getattr(ctypes, 'windll', None)
            if windll is None:
                return False
            SYNCHRONIZE = 0x00100000
            handle = windll.kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
            if not handle:
                return False
            try:
                WAIT_TIMEOUT = 0x00000102
                res = windll.kernel32.WaitForSingleObject(handle, 0)
                return res == WAIT_TIMEOUT
            finally:
                windll.kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _wait_for_pid_exit(pid, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.1)
    return not _pid_alive(pid)


def _rename_with_retry(src, dst, retry_timeout=5.0):
    deadline = time.monotonic() + retry_timeout
    while True:
        try:
            os.rename(src, dst)
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)


def _preserve_legacy_user_files(backup, target):
    """Preserve any unmigrated user files inside the release folder (e.g. when LOCALAPPDATA is unset)."""
    for rel in ('win/toolchain.json', 'win/gui_settings.json', 'win/sdk/out'):
        src = backup / rel
        dst = target / rel
        if src.exists() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.move(str(src), str(dst))
            except OSError:
                pass


def _show_error_dialog(message, title='NXNative Update Failed'):
    if os.name == 'nt':
        try:
            import ctypes
            windll = getattr(ctypes, 'windll', None)
            if windll is not None:
                windll.user32.MessageBoxW(None, message, title, 0x10)
        except Exception:
            pass
    else:
        print(f'[RED] {message}', file=sys.stderr)


def _report_swap_error(message, error_log=None):
    if error_log:
        try:
            Path(error_log).parent.mkdir(parents=True, exist_ok=True)
            Path(error_log).write_text(message + '\n', encoding='utf-8')
        except OSError:
            pass
    _show_error_dialog(message)


def apply_swap(target, staged, backup=None, pid=0, relaunch=False, cleanup_paths=(), wait_timeout=20.0, retry_timeout=5.0, error_log=None):
    """Wait for pid to exit, swap staged over target with backup/rollback, preserve user files, and optionally relaunch."""
    target = Path(target).resolve()
    staged = Path(staged).resolve()
    backup = Path(backup).resolve() if backup else target.parent / f'.nxnative-backup-{uuid.uuid4().hex}'

    if pid and not _wait_for_pid_exit(pid, timeout=wait_timeout):
        msg = f'Timed out waiting for NXNative (PID {pid}) to exit. Your existing installation was left untouched.'
        shutil.rmtree(staged, ignore_errors=True)
        _report_swap_error(msg, error_log)
        raise UpdateError(msg)

    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)

    # Step 1: Move existing install to backup
    try:
        _rename_with_retry(target, backup, retry_timeout=retry_timeout)
    except OSError as exc:
        msg = f'Could not replace "{target}" because a file is locked or in use ({exc}). Your existing installation was left untouched.'
        shutil.rmtree(staged, ignore_errors=True)
        _report_swap_error(msg, error_log)
        raise UpdateError(msg) from exc

    # Step 2: Move staged release into target (rollback backup -> target on failure)
    try:
        _rename_with_retry(staged, target, retry_timeout=retry_timeout)
    except OSError as exc:
        restored = False
        try:
            _rename_with_retry(backup, target, retry_timeout=retry_timeout)
            restored = True
        except OSError:
            restored = False
        shutil.rmtree(staged, ignore_errors=True)
        suffix = 'The previous release was restored.' if restored else f'Your previous release backup is at "{backup}".'
        msg = f'Failed to move the staged update into "{target}" ({exc}). {suffix}'
        _report_swap_error(msg, error_log)
        raise UpdateError(msg) from exc

    # Step 3: Preserve any unmigrated legacy user files, clean up backup & temp files
    _preserve_legacy_user_files(backup, target)
    shutil.rmtree(backup, ignore_errors=True)
    for item in cleanup_paths:
        p = Path(item)
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)

    # Step 4: Relaunch Build-IPA-GUI.bat using argv list (never shell string interpolation)
    if relaunch:
        launcher = target / 'Build-IPA-GUI.bat'
        if os.name == 'nt' and launcher.is_file():
            flags = getattr(subprocess, 'DETACHED_PROCESS', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0) | getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            subprocess.Popen(
                ['cmd.exe', '/c', str(launcher)],
                cwd=str(target),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )


def launch_swap_helper(target, staged, pid=None, relaunch=True, cleanup_paths=(), python_exe=None, error_log=None):
    """Copy this module outside target and spawn a detached swap helper with all paths passed as argv."""
    target = Path(target).resolve()
    staged = Path(staged).resolve()
    backup = target.parent / f'.nxnative-backup-{uuid.uuid4().hex}'
    helper = target.parent / f'.nxnative-swap-{uuid.uuid4().hex}.py'
    shutil.copy2(Path(__file__).resolve(), helper)

    exe = python_exe or sys.executable
    argv = [
        str(exe),
        str(helper),
        '--apply-swap',
        '--pid', str(os.getpid() if pid is None else pid),
        '--target', str(target),
        '--staged', str(staged),
        '--backup', str(backup),
        '--self-script', str(helper),
    ]
    if relaunch:
        argv.append('--relaunch')
    if error_log:
        argv.extend(['--error-log', str(error_log)])
    for item in cleanup_paths:
        argv.extend(['--cleanup', str(item)])

    popen_kw = {
        'cwd': str(target.parent),
        'stdin': subprocess.DEVNULL,
        'stdout': subprocess.DEVNULL,
        'stderr': subprocess.DEVNULL,
    }
    if os.name == 'nt':
        popen_kw['creationflags'] = (
            getattr(subprocess, 'DETACHED_PROCESS', 0)
            | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
            | getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        )
    else:
        popen_kw['start_new_session'] = True
    return subprocess.Popen(argv, **popen_kw)


def _main(argv=None):
    parser = argparse.ArgumentParser(description='NXNative Windows updater helper')
    parser.add_argument('--apply-swap', action='store_true')
    parser.add_argument('--pid', type=int, default=0)
    parser.add_argument('--target', type=Path)
    parser.add_argument('--staged', type=Path)
    parser.add_argument('--backup', type=Path)
    parser.add_argument('--relaunch', action='store_true')
    parser.add_argument('--cleanup', action='append', default=[])
    parser.add_argument('--self-script', type=Path)
    parser.add_argument('--error-log', type=Path)
    args = parser.parse_args(argv)
    if args.apply_swap:
        try:
            apply_swap(
                target=args.target,
                staged=args.staged,
                backup=args.backup,
                pid=args.pid,
                relaunch=args.relaunch,
                cleanup_paths=args.cleanup,
                error_log=args.error_log,
            )
        except UpdateError:
            return 1
        finally:
            if args.self_script:
                args.self_script.unlink(missing_ok=True)
        return 0
    res = check()
    print(res.message + (f' ({res.url})' if res.url else ''))
    return 0


if __name__ == '__main__':
    sys.exit(_main())
