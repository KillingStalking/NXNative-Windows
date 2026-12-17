"""Check the Windows fork for stable releases or source updates, without changing local files."""
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
from typing import Literal
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
FORK = 'chillsam0/NXNative-Windows'
WEB = 'https://github.com/' + FORK
RELEASES_URL = WEB + '/releases'
TAG = re.compile(r'win-v(\d+)\.(\d+)\.(\d+)')
Status = Literal['available', 'current', 'unknown', 'error']


@dataclass(frozen=True)
class UpdateResult:
    status: Status
    message: str
    url: str = ''
    local: str = ''


def version(tag):
    match = TAG.fullmatch(tag)
    if match: return tuple(map(int, match.groups()))
    return None


def fetch(endpoint):
    request = urllib.request.Request('https://api.github.com/repos/' + FORK + '/' + endpoint,
                                     headers={'User-Agent': 'NXNative-Windows', 'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(request, timeout=8) as response:
        return json.load(response)


def installed():
    stamp = ROOT / 'win/VERSION'
    if stamp.is_file(): return stamp.read_text(encoding='ascii').strip()
    try:
        return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, timeout=5,
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                                       stderr=subprocess.DEVNULL, text=True).strip()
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


def check():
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
        if is_release:
            tags = [r['tag_name'] for r in fetch('releases?per_page=100') if not r.get('draft') and
                    not r.get('prerelease') and version(r['tag_name'])]
            latest = max(tags, key=version, default=local)
            if version(latest) > version(local):
                return UpdateResult('available', f'{latest} is available. You have {local}.', WEB + '/releases/tag/' + latest, label)
            return UpdateResult('current', f'{local} is current.', '', label)
        result = fetch('compare/' + local + '...main?per_page=1')
        if result['ahead_by']:
            return UpdateResult(
                'available',
                f'The fork has {result["ahead_by"]} new commit(s) since {local[:8]}.',
                WEB + '/compare/' + local + '...main',
                label,
            )
        return UpdateResult('current', f'No new fork commits since {local[:8]}.', '', label)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError) as exc:
        return UpdateResult('error', _error_message(exc, is_git=is_git), RELEASES_URL, label)

