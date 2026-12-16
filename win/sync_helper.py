#!/usr/bin/env python3
"""Helper CLI for syncing the Windows port with upstream seedds/nxnative.

Subcommands (each writes structured JSON to --output and prints a brief summary):
  check          Fetch upstream (auto-detected seedds/nxnative or --remote) and classify changes.
  sync-games     Ensure all dm/games/* profiles in HEAD are checked out in sparse-checkout.
  rebuild-tools  Verify/rebuild native Windows dmsh_xlate.exe and nx_extract.exe with source SHAs.
  verify         Run tool-lock check, win/tests/test_win.py, win/doctor.py, and optional compile_check.py.
"""
import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_REPO = Path(__file__).resolve().parents[1]
DEFAULT_UPSTREAM_URL = 'https://github.com/seedds/nxnative.git'

MIRROR_PREFIXES = (
    'dm/ios/tools/build_ipa.sh',
    'dm/ios/Sources/',
    'dm/host/Makefile',
    'dm/gfx/tools/dmsh_xlate/',
    'dm/tools/nx_extract/',
    'dm/gfx/tools/dmsh_chain.h',
    'dm/gfx/tools/dmsh_chain.py',
    'dm/gfx/tools/pso_offline.py',
    'scripts/build_ipa_from_nsp.py',
)

COMPILE_CHECK_PREFIXES = (
    'dm/host/',
    'dm/gfx/nvn/',
    'dm/gfx/vk/',
    'dm/gfx/gl/',
    'dm/gfx/msl/',
    'dm/gfx/tex/',
    'dm/ios/Sources/',
    'dm/third_party/dav1d/',
    'dm/third_party/libvpx/',
    'dm/third_party/stb_vorbis/',
    'win/ios/',
    'win/build_app.py',
)


def _run(cmd, cwd, env=None, timeout=None):
    return subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        errors='replace',
        timeout=timeout,
    )


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')


def _matches(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(path == p or (p.endswith('/') and path.startswith(p)) for p in prefixes)


def _git_output(repo: Path, *args: str) -> str:
    r = _run(['git', *args], cwd=repo)
    if r.returncode != 0:
        raise RuntimeError(f'git {" ".join(args)} failed ({r.returncode}): {(r.stderr or r.stdout).strip()}')
    return r.stdout


def _missing_sparse_games(repo: Path, ref: str) -> tuple[bool, list[str]]:
    sc = _run(['git', 'sparse-checkout', 'list'], cwd=repo)
    if sc.returncode != 0:
        return True, []  # sparse-checkout not active
    entries = set(l.strip().strip('/') for l in sc.stdout.splitlines() if l.strip())
    if 'dm/games' in entries:
        return True, []
    tree = _git_output(repo, 'ls-tree', '-d', '--name-only', ref, 'dm/games/').splitlines()
    missing = sorted(d for d in tree if d.strip('/') not in entries)
    return False, missing


def _is_remote_url(value: str) -> bool:
    return '://' in value or value.startswith('git@') or value.endswith('.git')


def _find_upstream_remote(repo: Path) -> str | None:
    out = _git_output(repo, 'remote', '-v')
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[2] != '(fetch)':
            continue
        name, url = parts[0], parts[1].rstrip('/').lower()
        if url.endswith('.git'):
            url = url[:-4]
        if url.endswith(('/seedds/nxnative', ':seedds/nxnative')):
            return name
    return None


def _resolve_upstream(repo: Path, remote: str | None, branch: str) -> tuple[str, str]:
    target = remote or _find_upstream_remote(repo) or DEFAULT_UPSTREAM_URL
    if _is_remote_url(target):
        _git_output(repo, 'fetch', '--no-tags', target, branch)
        return target, 'FETCH_HEAD'
    _git_output(repo, 'fetch', target, branch)
    return target, f'{target}/{branch}'


def cmd_check(repo: Path, out: Path, remote: str | None = None, branch: str = 'main') -> int:
    remote_label, target_ref = _resolve_upstream(repo, remote, branch)
    head = _git_output(repo, 'rev-parse', '--short', 'HEAD').strip()
    upstream = _git_output(repo, 'rev-parse', '--short', target_ref).strip()
    commits = [l for l in _git_output(repo, 'log', '--oneline', f'HEAD..{target_ref}').splitlines() if l.strip()]
    local_modified = sorted(l for l in _git_output(repo, 'diff', '--name-only').splitlines() if l.strip())
    fork_modified = sorted(l for l in _git_output(repo, 'diff', '--name-only', f'{target_ref}...HEAD').splitlines() if l.strip())

    # Three-dot tree-only diff: avoids downloading blobs on partial clones and
    # isolates upstream changes since merge-base even on diverged fork branches.
    diff_lines = [l for l in _git_output(repo, 'diff', '--name-status', f'HEAD...{target_ref}').splitlines() if l.strip()]
    changed = []
    for line in diff_lines:
        parts = line.split('\t')
        status = parts[0]
        path = parts[-1]
        changed.append({'status': status, 'path': path})

    changed_paths = [c['path'] for c in changed]
    local_set = set(local_modified)
    fork_set = set(fork_modified)
    overlap = sorted(p for p in changed_paths if p in local_set)
    fork_overlap = sorted(p for p in changed_paths if p in fork_set)
    mirror = [c for c in changed if _matches(c['path'], MIRROR_PREFIXES)]
    needs_xlate = any(p.startswith(('dm/gfx/tools/dmsh_xlate/', 'dm/third_party/ryujinx/')) for p in changed_paths)
    needs_nx = any(p.startswith('dm/tools/nx_extract/') for p in changed_paths)
    needs_compile = any(_matches(p, COMPILE_CHECK_PREFIXES) for p in changed_paths)
    chain_changed = 'dm/gfx/nvn/dmsh_chain.h' in changed_paths
    has_wildcard, missing_games = _missing_sparse_games(repo, target_ref)

    report = {
        'repo': str(repo),
        'remote': remote_label,
        'branch': branch,
        'upstream_ref': target_ref,
        'head': head,
        'upstream': upstream,
        'up_to_date': len(commits) == 0,
        'commit_count': len(commits),
        'commits': commits,
        'local_modified': local_modified,
        'overlap_with_local_patches': overlap,
        'overlap_with_fork_patches': fork_overlap,
        'win_mirror_changes': mirror,
        'chain_changed': chain_changed,
        'needs_xlate_rebuild': needs_xlate,
        'needs_nx_extract_rebuild': needs_nx,
        'needs_compile_check': needs_compile,
        'sparse_games_wildcard': has_wildcard,
        'missing_sparse_games': missing_games,
        'changed_file_count': len(changed),
    }
    _write_json(out, report)
    if report['up_to_date']:
        print(f'Already up to date at {head} (upstream {upstream}). Report written to: {out}')
    else:
        print(
            f'{len(commits)} upstream commit(s) available ({head} -> {upstream}); '
            f'overlap={len(overlap)}, fork_overlap={len(fork_overlap)}, mirror={len(mirror)}, '
            f'compile_check={needs_compile}, missing_games={len(missing_games)}. Report written to: {out}'
        )
    return 0


def cmd_sync_games(repo: Path, out: Path) -> int:
    has_wildcard, missing = _missing_sparse_games(repo, 'HEAD')
    added = []
    if not has_wildcard:
        for game_dir in missing:
            last_err = ''
            for attempt in range(3):
                r = _run(['git', 'sparse-checkout', 'add', game_dir], cwd=repo)
                if r.returncode == 0:
                    added.append(game_dir)
                    break
                last_err = (r.stderr or r.stdout).strip()
                time.sleep(2 * (attempt + 1))
            else:
                _write_json(out, {'ok': False, 'failed': game_dir, 'error': last_err, 'added': added})
                print(f'Failed to add {game_dir}: {last_err}', file=sys.stderr)
                return 1
        r = _run(['git', 'sparse-checkout', 'add', 'dm/games'], cwd=repo)
        if r.returncode != 0:
            err = (r.stderr or r.stdout).strip()
            _write_json(out, {'ok': False, 'failed': 'dm/games', 'error': err, 'added': added})
            print(f'Failed to enable dm/games wildcard: {err}', file=sys.stderr)
            return 1

    report = {
        'ok': True,
        'already_wildcard': has_wildcard,
        'added': added,
        'wildcard_active': True,
    }
    _write_json(out, report)
    print(f'Sparse-checkout games synced (added {len(added)}, wildcard active). Report written to: {out}')
    return 0


def _read_sha(exe: Path) -> str | None:
    if not exe.is_file():
        return None
    r = _run([exe, '--source-sha'], cwd=exe.parent, timeout=60)
    return r.stdout.strip() if r.returncode == 0 else None


def _expected_shas(repo: Path) -> tuple[str, str]:
    shim = str(repo / 'win/pyshim')
    if shim not in sys.path:
        sys.path.insert(0, shim)
    if 'sitecustomize' not in sys.modules:
        import sitecustomize  # noqa: F401
    gfx_tools = str(repo / 'dm/gfx/tools')
    if gfx_tools not in sys.path:
        sys.path.insert(0, gfx_tools)
    import dmsh_chain

    want_xl = dmsh_chain.xlate_source_sha()
    spec = importlib.util.spec_from_file_location('build_ipa_from_nsp_sha', repo / 'scripts/build_ipa_from_nsp.py')
    if spec is None or spec.loader is None:
        raise RuntimeError(f'Cannot load {repo / "scripts/build_ipa_from_nsp.py"}')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    want_nx = mod.nx_extract_source_sha(repo)
    return want_xl, want_nx


def cmd_rebuild_tools(repo: Path, out: Path, force: bool) -> int:
    want_xl, want_nx = _expected_shas(repo)
    exe_ext = '.exe' if os.name == 'nt' else ''
    specs = [
        (
            'dmsh_xlate',
            repo / 'dm/gfx/tools/dmsh_xlate/dmsh_xlate.csproj',
            repo / 'win/build/tools/dmsh_xlate',
            f'dmsh_xlate{exe_ext}',
            want_xl,
            [f'-p:XlateSourceSha={want_xl}'],
        ),
        (
            'nx_extract',
            repo / 'dm/tools/nx_extract/nx_extract.csproj',
            repo / 'win/build/tools/nx_extract',
            f'nx_extract{exe_ext}',
            want_nx,
            [],
        ),
    ]

    results = {}
    ok = True
    for name, proj, out_dir, exe_name, want_sha, extra in specs:
        exe = out_dir / exe_name
        before = _read_sha(exe)
        rebuilt = False
        build_err = ''
        if force or before != want_sha:
            r = _run(
                ['dotnet', 'build', proj, '-c', 'Release', '-p:PublishAot=false', *extra, '-o', out_dir, '-nologo'],
                cwd=repo,
            )
            rebuilt = True
            if r.returncode != 0:
                ok = False
                build_err = ((r.stderr or '') + '\n' + (r.stdout or '')).strip()[-2000:]
        after = _read_sha(exe)
        matched = after == want_sha
        if not matched:
            ok = False
        results[name] = {
            'exe': str(exe),
            'want_sha': want_sha,
            'before_sha': before,
            'after_sha': after,
            'rebuilt': rebuilt,
            'match': matched,
            'error': build_err,
        }

    report = {'ok': ok, 'tools': results}
    _write_json(out, report)
    if not ok:
        print(f'Tool rebuild/verification failed. See: {out}', file=sys.stderr)
        return 1
    summary = ', '.join(f'{k}={"rebuilt" if v["rebuilt"] else "up-to-date"} ({v["after_sha"]})' for k, v in results.items())
    print(f'Tools verified: {summary}. Report written to: {out}')
    return 0


def cmd_verify(repo: Path, out: Path, compile_check: bool, game: str) -> int:
    win_dir = repo / 'win'
    if str(win_dir) not in sys.path:
        sys.path.insert(0, str(win_dir))
    import toolchain as tc

    env = dict(os.environ)
    shim = str(win_dir / 'pyshim')
    pp = [p for p in env.get('PYTHONPATH', '').split(os.pathsep) if p and p != shim]
    env['PYTHONPATH'] = os.pathsep.join([shim] + pp)
    env['PYTHONUTF8'] = '1'
    env['DM_ALLOW_OTHER_METAL'] = '1'
    sc = tc.tool_on_path('spirv-cross')
    if sc:
        env['SPIRV_CROSS'] = str(sc)

    checks = {}
    all_ok = True

    # 1. own_compilers.check_tools() + DMSH_CHAIN
    code = (
        'import json, sys; '
        f'sys.path.insert(0, {str(repo / "dm/gfx/tools")!r}); '
        'import dmsh_chain, own_compilers; '
        'bad = own_compilers.check_tools(); '
        'print("JSON:" + json.dumps({"chain": dmsh_chain.version(), "bad": bad})); '
        'sys.exit(0 if not bad else 1)'
    )
    r = _run([sys.executable, '-c', code], cwd=repo, env=env, timeout=120)
    chain_ver = ''
    bad_tools = []
    for line in r.stdout.splitlines():
        if line.startswith('JSON:'):
            parsed = json.loads(line[5:])
            chain_ver = parsed.get('chain', '')
            bad_tools = parsed.get('bad', [])
    checks['tool_lock'] = {
        'ok': r.returncode == 0,
        'chain': chain_ver,
        'bad': bad_tools,
        'output': (r.stdout + r.stderr).strip()[-1500:],
    }
    if r.returncode != 0:
        all_ok = False

    # 2. win/tests/test_win.py
    r = _run([sys.executable, win_dir / 'tests/test_win.py'], cwd=repo, env=env, timeout=120)
    checks['test_win'] = {
        'ok': r.returncode == 0,
        'tail': ((r.stdout or '') + '\n' + (r.stderr or '')).strip().splitlines()[-15:],
    }
    if r.returncode != 0:
        all_ok = False

    # 3. win/doctor.py --json
    r = _run([sys.executable, win_dir / 'doctor.py', '--json'], cwd=repo, env=env, timeout=120)
    doc_items = []
    try:
        doc_items = json.loads(r.stdout)
    except ValueError:
        pass
    missing_req = [x for x in doc_items if x.get('required') and not x.get('ok')]
    checks['doctor'] = {
        'ok': r.returncode == 0,
        'total': len(doc_items),
        'missing_required': missing_req,
    }
    if r.returncode != 0:
        all_ok = False

    # 4. Optional full iOS compile + link + sign check
    if compile_check:
        r = _run([sys.executable, win_dir / 'compile_check.py', game], cwd=repo, env=env, timeout=600)
        checks['compile_check'] = {
            'ok': r.returncode == 0,
            'game': game,
            'tail': ((r.stdout or '') + '\n' + (r.stderr or '')).strip().splitlines()[-20:],
        }
        if r.returncode != 0:
            all_ok = False

    report = {'ok': all_ok, 'chain': chain_ver, 'checks': checks}
    _write_json(out, report)
    if not all_ok:
        failed = [k for k, v in checks.items() if not v['ok']]
        print(f'Verification FAILED ({", ".join(failed)}). Report written to: {out}', file=sys.stderr)
        return 1
    print(f'All checks passed (chain={chain_ver}, compile_check={compile_check}). Report written to: {out}')
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description='nxnative Windows upstream sync helper')
    ap.add_argument('--repo', type=Path, default=DEFAULT_REPO, help='Path to nxnative repository root')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_check = sub.add_parser('check', help='Fetch upstream and audit upstream changes')
    p_check.add_argument('--output', type=Path, required=True, help='JSON output file path')
    p_check.add_argument('--remote', default=None, help='Upstream remote name or URL (auto-detects seedds/nxnative if omitted)')
    p_check.add_argument('--branch', default='main', help='Upstream branch to check (default: main)')

    p_games = sub.add_parser('sync-games', help='Ensure all dm/games/* profiles are checked out')
    p_games.add_argument('--output', type=Path, required=True, help='JSON output file path')

    p_tools = sub.add_parser('rebuild-tools', help='Verify and rebuild dmsh_xlate.exe and nx_extract.exe')
    p_tools.add_argument('--output', type=Path, required=True, help='JSON output file path')
    p_tools.add_argument('--force', action='store_true', help='Force rebuild even when --source-sha matches')

    p_verify = sub.add_parser('verify', help='Run Windows port verification suite')
    p_verify.add_argument('--output', type=Path, required=True, help='JSON output file path')
    p_verify.add_argument('--compile-check', action='store_true', help='Run full win/compile_check.py')
    p_verify.add_argument('--game', default='01007EF00011E000', help='Game profile ID for compile_check.py')

    args = ap.parse_args()
    repo = args.repo.resolve()
    if not (repo / '.git').exists():
        print(f'Not a git repository: {repo}', file=sys.stderr)
        return 1

    try:
        if args.cmd == 'check':
            return cmd_check(repo, args.output, args.remote, args.branch)
        if args.cmd == 'sync-games':
            return cmd_sync_games(repo, args.output)
        if args.cmd == 'rebuild-tools':
            return cmd_rebuild_tools(repo, args.output, args.force)
        if args.cmd == 'verify':
            return cmd_verify(repo, args.output, args.compile_check, args.game)
    except Exception as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 1
    return 1


if __name__ == '__main__':
    sys.exit(main())
