"""Shared archive extraction path and symlink confinement helpers (stdlib-only)."""
import os
from pathlib import Path, PurePosixPath, PureWindowsPath


def _check_anchored_or_bad(path_str: str, *, allow_backslash: bool = False, label: str = 'archive path') -> str:
    """Validate path_str is a non-empty relative path without NULs, drives, UNC roots, or disallowed backslashes."""
    if not isinstance(path_str, str) or not path_str or '\0' in path_str:
        raise ValueError(f'unsafe {label}: {path_str!r}')
    if not allow_backslash and '\\' in path_str:
        raise ValueError(f'unsafe {label}: {path_str!r}')
    norm = path_str.replace('\\', '/') if allow_backslash else path_str
    pp = PurePosixPath(norm)
    pw_orig, pw_norm = PureWindowsPath(path_str), PureWindowsPath(norm)
    if (
        norm.startswith('/')
        or os.path.isabs(path_str)
        or os.path.isabs(norm)
        or pp.is_absolute()
        or bool(pp.root)
        or pw_orig.is_absolute()
        or bool(pw_orig.drive)
        or bool(pw_orig.root)
        or pw_norm.is_absolute()
        or bool(pw_norm.drive)
        or bool(pw_norm.root)
    ):
        raise ValueError(f'unsafe {label}: {path_str!r}')
    return norm


def safe_extract_path(
    out_root: str | os.PathLike[str],
    rel_path: str,
    *,
    allow_backslash: bool = False,
    reject_empty_or_dot_segments: bool = False,
) -> Path:
    """Resolve rel_path strictly inside out_root, raising ValueError on traversal, anchored/drive paths, NULs, or symlink escapes."""
    norm = _check_anchored_or_bad(rel_path, allow_backslash=allow_backslash)
    if reject_empty_or_dot_segments:
        parts = tuple(norm.split('/'))
        if any(part in ('', '.', '..') for part in parts):
            raise ValueError(f'unsafe archive path: {rel_path!r}')
    else:
        pp, pw = PurePosixPath(norm), PureWindowsPath(norm)
        parts = pp.parts
        if not parts or '..' in parts or '..' in pw.parts:
            raise ValueError(f'unsafe archive path: {rel_path!r}')
    root = Path(out_root).resolve()
    dst = root.joinpath(*parts).resolve()
    if dst == root or not dst.is_relative_to(root):
        raise ValueError(f'unsafe archive path: {rel_path!r}')
    return dst


def safe_symlink_target(out_root: str | os.PathLike[str], dst: str | os.PathLike[str], target: str) -> Path:
    """Resolve a relative symlink target from dst.parent strictly inside out_root, raising ValueError if unsafe."""
    norm = _check_anchored_or_bad(target, allow_backslash=False, label='symlink target')
    root = Path(out_root).resolve()
    src = (Path(dst).parent / PurePosixPath(norm)).resolve()
    if src == root or not src.is_relative_to(root):
        raise ValueError(f'unsafe symlink target: {target!r}')
    return src
