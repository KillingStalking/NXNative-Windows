"""Check the Windows fork for stable releases or source updates, without changing local files."""
import json
from pathlib import Path
import re
import subprocess
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
FORK = 'chillsam0/NXNative-Windows'
WEB = 'https://github.com/' + FORK
TAG = re.compile(r'win-v(\d+)\.(\d+)\.(\d+)')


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


def check():
    local = installed()
    local_v = version(local)
    if local_v is not None:
        tags = [r['tag_name'] for r in fetch('releases?per_page=100') if not r.get('draft') and
                not r.get('prerelease') and version(r['tag_name']) is not None]
        latest = max(tags, key=lambda tag: version(tag) or (), default=local)
        latest_v = version(latest)
        if latest_v is not None and latest_v > local_v:
            return f'{latest} is available. You have {local}.', WEB + '/releases/tag/' + latest
        return f'{local} is current.', ''
    if re.fullmatch('[a-f0-9]{40}', local):
        result = fetch('compare/' + local + '...main?per_page=1')
        if result['ahead_by']:
            return f'The fork has {result["ahead_by"]} new commit(s) since {local[:8]}.', WEB + '/compare/' + local + '...main'
        return f'No new fork commits since {local[:8]}.', ''
    return 'This build has no version information.', WEB + '/releases'
