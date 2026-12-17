"""Shared native Windows .NET tool specifications, SHA cache, and ReadyToRun builder."""
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess


@dataclass(frozen=True)
class ToolSpec:
    name: str
    proj_rel: str
    out_rel: str
    exe_name: str
    sha_prop: str | None = None

    def proj_path(self, repo: Path) -> Path:
        return Path(repo) / self.proj_rel

    def out_dir(self, repo: Path) -> Path:
        return Path(repo) / self.out_rel

    def exe_path(self, repo: Path) -> Path:
        ext = '.exe' if os.name == 'nt' else ''
        return self.out_dir(repo) / f'{self.exe_name}{ext}'

    def extra_build_args(self, want_sha: str) -> tuple[str, ...]:
        if self.sha_prop:
            return (f'-p:{self.sha_prop}={want_sha}',)
        return ()


TOOL_SPECS: dict[str, ToolSpec] = {
    'dmsh_xlate': ToolSpec(
        name='dmsh_xlate',
        proj_rel='dm/gfx/tools/dmsh_xlate/dmsh_xlate.csproj',
        out_rel='win/build/tools/dmsh_xlate',
        exe_name='dmsh_xlate',
        sha_prop='XlateSourceSha',
    ),
    'nx_extract': ToolSpec(
        name='nx_extract',
        proj_rel='dm/tools/nx_extract/nx_extract.csproj',
        out_rel='win/build/tools/nx_extract',
        exe_name='nx_extract',
    ),
}


def cached_tool_sha(exe: Path) -> str | None:
    """Include the managed DLL because an updated tool can keep the same .NET apphost."""
    exe = Path(exe)
    if not exe.is_file():
        return None
    try:
        st = exe.stat()
        cf = exe.with_suffix('.sha_cache')
        dll = exe.with_suffix('.dll').stat()
        tag = f'{st.st_size}:{st.st_mtime_ns}:{dll.st_size}:{dll.st_mtime_ns}'
        if cf.is_file():
            lines = cf.read_text(encoding='utf-8').splitlines()
            if len(lines) == 2 and lines[0] == tag:
                return lines[1].strip()
    except OSError:
        tag = None
    r = subprocess.run([str(exe), '--source-sha'], capture_output=True, text=True, timeout=60, errors='replace')
    if r.returncode != 0:
        return None
    got = r.stdout.strip()
    if tag is not None:
        try:
            exe.with_suffix('.sha_cache').write_text(f'{tag}\n{got}\n', encoding='utf-8')
        except OSError:
            pass
    return got


def ensure_tool(
    repo: Path,
    tool: str | ToolSpec,
    want_sha: str,
    *,
    force: bool = False,
    on_build=None,
) -> dict:
    """Ensure a native .NET tool is built with ReadyToRun (or plain build fallback) and up to date."""
    spec = TOOL_SPECS[tool] if isinstance(tool, str) else tool
    repo = Path(repo)
    out_dir = spec.out_dir(repo)
    exe = spec.exe_path(repo)
    r2r_mark = out_dir / '.r2r'
    before_sha = cached_tool_sha(exe)

    if not force and exe.is_file() and r2r_mark.is_file() and before_sha == want_sha:
        return {
            'exe': str(exe),
            'want_sha': want_sha,
            'before_sha': before_sha,
            'after_sha': before_sha,
            'rebuilt': False,
            'match': True,
            'error': '',
        }

    if on_build is not None:
        on_build(spec)

    proj = spec.proj_path(repo)
    extra_args = spec.extra_build_args(want_sha)

    # PublishReadyToRun precompiles IL to native x64/arm64 code so every invocation skips CLR JIT (~3-5x faster).
    r = subprocess.run(
        [
            'dotnet', 'publish', str(proj), '-c', 'Release',
            '-p:PublishAot=false', '-p:PublishReadyToRun=true',
            '--self-contained', 'false', *extra_args,
            '-o', str(out_dir), '-v', 'quiet', '-nologo',
        ],
        cwd=str(repo),
        capture_output=True,
        text=True,
        errors='replace',
    )
    if r.returncode != 0 or not exe.is_file():
        r = subprocess.run(
            [
                'dotnet', 'build', str(proj), '-c', 'Release',
                '-p:PublishAot=false', *extra_args,
                '-o', str(out_dir), '-v', 'quiet', '-nologo',
            ],
            cwd=str(repo),
            capture_output=True,
            text=True,
            errors='replace',
        )

    if r.returncode != 0 or not exe.is_file():
        build_err = ((r.stderr or '') + '\n' + (r.stdout or '')).strip()[-2000:]
        if not build_err:
            build_err = f'missing output executable: {exe}'
        after_sha = cached_tool_sha(exe)
        return {
            'exe': str(exe),
            'want_sha': want_sha,
            'before_sha': before_sha,
            'after_sha': after_sha,
            'rebuilt': True,
            'match': False,
            'error': build_err,
        }

    try:
        r2r_mark.write_text('1\n', encoding='utf-8')
    except OSError:
        pass
    try:
        exe.with_suffix('.sha_cache').unlink(missing_ok=True)
    except OSError:
        pass

    after_sha = cached_tool_sha(exe)
    return {
        'exe': str(exe),
        'want_sha': want_sha,
        'before_sha': before_sha,
        'after_sha': after_sha,
        'rebuilt': True,
        'match': after_sha == want_sha,
        'error': '',
    }
