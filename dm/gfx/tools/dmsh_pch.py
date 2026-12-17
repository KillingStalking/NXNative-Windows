#!/usr/bin/env python3
# A precompiled header for the shader libraries' Metal compiles (dmsh_build.py mac_compile, ios_metal.compile). Each compile is a new metal process, and most of its front end was instantiating
# Metal's texture classes again: about 90 ms for each of the argument buffer's texture types and for its memory_coherence_device copy, 80% of a typical shader's front end (GitHub issue #1036).
# The module cache holds those templates, not their instantiations; this header holds the instantiations, so a compile reads them instead of making them.
# The translated source stays as it was: the header only adds the two includes the sources start with and completes classes, and declares no name. A class left out of CLASSES costs only its
# time. The output is byte-identical (checked on a shader of every kind in make(), so a compiler that behaves otherwise builds without the header), so -include-pch is not in the compile records
# (dmsh_build.py MAC_RECORD, ios_metal.RECORD), and like dmsh_mtlcache.py this file is not part of the chain version: it never changes the code in an output, it only makes one faster and keeps the source's name out of it (_run).
# One header per compile convention, made at the first compile of a process (about 2 s) and removed when it ends. Environment: DMSH_PCH=0 compiles without it.
import atexit, json, os, re, shutil, subprocess, sys, tempfile, threading
from typing import cast

SAMPLED = ('texture2d', 'texture2d_array', 'texture3d', 'texturecube', 'texturecube_array', 'depth2d', 'depth2d_array', 'depthcube', 'depthcube_array')
WRITTEN = ('texture2d', 'texture2d_array', 'texture3d')
CLASSES = ([f'metal::{k}<float, metal::access::sample, metal::memory_coherence_{c}>' for k in SAMPLED for c in ('threadgroup', 'device')] +
           [f'metal::{k}<float, metal::access::write, metal::memory_coherence_threadgroup>' for k in WRITTEN])   # what shaders of eight games instantiated (-ftime-trace): float, sampled or written
HEADER = '#include <metal_stdlib>\n#include <simd/simd.h>\n' + ''.join(f'static_assert(sizeof({c}) > 0);\n' for c in CLASSES)
PROBE = '''#include <metal_stdlib>
#include <simd/simd.h>
using namespace metal;
struct set0 { texture2d<float> a [[id(0)]]; texture2d_array<float> b [[id(1)]]; texture3d<float> c [[id(2)]]; texturecube<float> d [[id(3)]]; depth2d_array<float> e [[id(4)]]; sampler s [[id(5)]]; };
struct main0_in { float4 uv [[user(locn0)]]; };
fragment float4 main0(main0_in in [[stage_in]], constant set0& t [[buffer(0)]])
{
    return t.a.sample(t.s, in.uv.xy) + t.b.sample(t.s, in.uv.xy, 0u) + t.c.sample(t.s, in.uv.xyz) + t.d.sample(t.s, in.uv.xyz) + t.e.sample(t.s, in.uv.xy, 0u);
}
'''
_lock, _headers = threading.Lock(), {}
_frontends = {}  # verified Windows compiler arguments, valid only for the lifetime of this PCH
_pch_flags = {}  # extra driver flags required by a PCH (e.g. ('-fno-modules',) on Windows)
_spawn_lock = threading.Lock()
if hasattr(os, 'register_at_fork'):
    def _reset_spawn_lock():
        global _spawn_lock
        _spawn_lock = threading.Lock()
    os.register_at_fork(after_in_child=_reset_spawn_lock)


def spawn_run(args, *, input=None, capture_output=False, timeout=None, check=False, **kwargs):
    """Run a child process with posix_spawn on macOS (close_fds=False) without leaking pipes across threads.
    CPython falls back to fork_exec on macOS whenever close_fds=True (_HAVE_POSIX_SPAWN_CLOSEFROM is False).
    Because macOS lacks pipe2(), os.pipe() creates fds briefly before setting FD_CLOEXEC; holding _spawn_lock
    only around Popen(...) serializes pipe creation and posix_spawn while child processes run concurrently."""
    if input is not None:
        if kwargs.get('stdin') is not None:
            raise ValueError('stdin and input arguments may not both be used.')
        kwargs['stdin'] = subprocess.PIPE
    if capture_output:
        if kwargs.get('stdout') is not None or kwargs.get('stderr') is not None:
            raise ValueError('stdout and stderr arguments may not both be used with capture_output.')
        kwargs['stdout'] = subprocess.PIPE
        kwargs['stderr'] = subprocess.PIPE
    if os.name == 'nt':
        # Windows uses PROC_THREAD_ATTRIBUTE_HANDLE_LIST with close_fds=True (no handle leaks, fully concurrent CreateProcessW)
        proc = subprocess.Popen(args, **kwargs)
    else:
        if not kwargs.get('pass_fds'):
            kwargs.setdefault('close_fds', False)
        with _spawn_lock:
            proc = subprocess.Popen(args, **kwargs)
    with proc:
        try:
            stdout, stderr = proc.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        except BaseException:
            proc.kill()
            raise
        retcode = proc.wait()
        if check and retcode:
            raise subprocess.CalledProcessError(retcode, proc.args, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(proc.args, retcode, stdout, stderr)


_QUOTED_TOKEN = r'"(?:[^"\\]|\\.)*"'
_QUOTED_LINE_RE = re.compile(_QUOTED_TOKEN + r'(?:\s+' + _QUOTED_TOKEN + r')*')
_QUOTED_TOKEN_RE = re.compile(_QUOTED_TOKEN)


def windows_cc1_enabled():
    """Return True when the Windows Metal -cc1 fast path is enabled."""
    return os.name == 'nt' and os.environ.get('NXW_METAL_CC1') != '0'


def resolve_windows_metal_exe(metal, *, require_abs=True):
    """Resolve the concrete Windows metal.exe path from a metal command or xcrun invocation."""
    if not metal: return None
    exe = metal[0]
    if len(metal) >= 4 and metal[0] == 'xcrun' and metal[1] == '-sdk' and metal[3] == 'metal':
        found = subprocess.run(['xcrun', '-sdk', metal[2], '-f', 'metal'], capture_output=True, text=True)
        if found.returncode: return None
        exe = found.stdout.strip()
    if not exe or os.path.basename(exe).lower() != 'metal.exe': return None
    if require_abs and not os.path.isabs(exe): return None
    return exe


def parse_metal_trace(trace, expected_lines):
    """Parse quoted command lines emitted by `metal -###`; return None unless exact count and valid quoting."""
    lines = [line.strip() for line in trace.splitlines() if line.lstrip().startswith('"')]
    if len(lines) != expected_lines: return None
    commands = []
    for line in lines:
        if not _QUOTED_LINE_RE.fullmatch(line): return None
        try: commands.append([json.loads(word) for word in _QUOTED_TOKEN_RE.findall(line)])
        except ValueError: return None
    return commands


def is_valid_cc1_command(args, exe):
    """Check that a parsed -### command invokes exe as a -cc1 -emit-llvm-bc compile with one -o."""
    return (bool(args) and os.path.normcase(args[0]) == os.path.normcase(exe)
            and args[1:2] == ['-cc1'] and args.count('-o') == 1
            and args.index('-o') + 1 < len(args) and '-emit-llvm-bc' in args)


def tune_cc1_args(args, extra_flags=('-w',)):
    """Strip per-compile system-header validation and append deduplicated fast-path flags."""
    tuned = [a for a in args if a != '-fmodules-validate-system-headers']
    for flag in extra_flags:
        if flag not in tuned:
            tuned.append(flag)
    return tuned


def _frontend_args(exe, pch, trace):
    """Read only the single, quoted stdin-to-AIR command we know how to replay."""
    parsed = parse_metal_trace(trace, 1)
    if not parsed: return None
    args = parsed[0]
    if (not is_valid_cc1_command(args, exe)
            or args[-5:] != ['-o', 'dmsh.air', '-x', 'metal', '-']
            or args.count('-include-pch') != 1
            or args[args.index('-include-pch') + 1] != pch):
        return None
    # Always launch the original executable, with only the output path variable.
    return [exe, *args[1:-5]]


def _windows_frontend(metal, pch, src, plain, extra=()):
    # The Windows driver repeatedly resolves the SDK, resource paths and
    # target. Let this installed driver expand the exact command once.
    if not windows_cc1_enabled(): return
    try:
        exe = resolve_windows_metal_exe(metal)
        if not exe: return
        trace = spawn_run([*metal, *extra, '-include-pch', pch, '-###', '-x', 'metal', '-', '-o', 'dmsh.air'],
                          input=b'', capture_output=True)
        if trace.returncode: return
        stderr_text = trace.stderr.decode('utf-8') if isinstance(trace.stderr, bytes) else (trace.stderr or '')
        args = _frontend_args(exe, pch, stderr_text)
        if not args: return
        # Skip per-compile PCH/system-header re-validation and warning formatting on the verified
        # fast path; if the tuned flags fail or alter a single byte, fall back to the raw -cc1 args.
        tuned = tune_cc1_args(args, ('-fno-validate-pch', '-w'))
        air = os.path.join(os.path.dirname(pch), 'frontend.air')
        for cand in (tuned, args):
            result = _run_frontend(cand, src, air)
            if result.returncode: continue
            with open(air, 'rb') as f:
                if f.read() == plain:
                    _frontends[pch] = cand
                    return
    except (OSError, ValueError):
        return  # unsupported driver format or command line


def _run_frontend(args, msl, air):
    with open(msl, 'rb') as f:
        return spawn_run([*args, '-o', air, '-x', 'metal', '-'], stdin=f, capture_output=True)


def make(metal):
    """The header for a compile convention (the metal command up to its source, with -c), checked on PROBE. Returns its path, or (None, why it is not used)"""
    d = tempfile.mkdtemp(prefix='pch_', dir=os.environ.get('WORK'))   # not dmsh_*: that is the build's own temporary folder, which the NSP script's progress looks for
    atexit.register(shutil.rmtree, d, ignore_errors=True)
    h, pch, src = os.path.join(d, 'prefix.h'), os.path.join(d, 'prefix.pch'), os.path.join(d, 'probe.metal')
    with open(h, 'w') as f: f.write(HEADER)
    with open(src, 'w') as f: f.write(PROBE)
    # On Windows, a self-contained -fno-modules PCH avoids Clang's shared ModuleCache locking
    # and per-compile system-header stat validation while producing byte-identical AIR.
    # Fall back to the ordinary module-backed PCH if -fno-modules fails or differs on PROBE.
    plain_air = os.path.join(d, 'plain.air')
    if windows_cc1_enabled():
        variants = (('-fno-modules',), ())
    else:
        variants = ((),)
    plain = None
    last_why = 'it does not build'
    for extra in variants:
        r = spawn_run([*(a for a in metal if a != '-c'), *extra, '-x', 'metal-header', h, '-o', pch], capture_output=True, text=True)
        if r.returncode:
            last_why = f'it does not build: {r.stderr.strip()[:200]}'
            continue
        if plain is None:
            if os.name == 'nt':
                # The input name affects AIR. Test all paths with the same stdin
                # convention as the real compiler invocation.
                r = _run(metal, src, plain_air, capture_output=True, text=True)
            else:
                r = spawn_run([*metal, src, '-o', plain_air], capture_output=True, text=True)
            if r.returncode: return None, f'a test shader does not compile: {r.stderr.strip()[:200]}'
            with open(plain_air, 'rb') as f: plain = f.read()
        header_air = os.path.join(d, 'header.air')
        if os.name == 'nt':
            r = _run([*metal, *extra, '-include-pch', pch], src, header_air, capture_output=True, text=True)
        else:
            r = spawn_run([*metal, *extra, '-include-pch', pch, src, '-o', header_air], capture_output=True, text=True)
        if r.returncode:
            last_why = f'a test shader does not compile: {r.stderr.strip()[:200]}'
            continue
        with open(header_air, 'rb') as f:
            if f.read() != plain:
                last_why = 'a test shader compiled with it differs'
                continue
        if extra: _pch_flags[pch] = extra
        _windows_frontend(metal, pch, src, plain, extra)
        return pch, None
    return None, last_why


def header(metal):   # the path of the convention's header, None when it is not used (said once)
    if os.environ.get('DMSH_PCH') == '0': return None
    with _lock:   # the other workers wait for it: compiling without it would be slower than the wait
        if tuple(metal) not in _headers:
            pch, why = make(metal)
            if why: print(f'note: no precompiled Metal header for {" ".join(metal)}, so each compile takes longer: {why}', flush=True)
            _headers[tuple(metal)] = pch
        return _headers[tuple(metal)]


def _run(metal, msl, air, **kw):
    # The source on standard input, so no file name reaches the compiler: clang names a source's static initializer after its file (_GLOBAL__sub_I_<name>, which any function constant brings),
    # so the same text under two names gave two libraries, and shaders sharing a source (3,936 of Breath of the Wild's 10,560 pixel shaders, in their _bl) took the bytes of whichever compiled first
    with open(msl, 'rb') as f: return spawn_run([*metal, '-x', 'metal', '-', '-o', air], stdin=f, **kw)


def compile(metal, msl, air):
    """metal (the command up to its source, with -c) on msl → air. A compile that fails with the header runs again without it, so what a failure reports and raises (CalledProcessError) is the plain compile's"""
    pch = header(metal)
    if pch:
        args = _frontends.get(pch)
        try: r = _run_frontend(args, msl, air) if args else None
        except (OSError, ValueError): r = None
        if r is None or r.returncode:
            r = _run([*metal, *_pch_flags.get(pch, ()), '-include-pch', pch], msl, air, capture_output=True, text=False)
        if not r.returncode:
            sys.stderr.buffer.write(cast(bytes, r.stderr)); sys.stderr.flush()
            return
    try: _run(metal, msl, air, check=True)
    except subprocess.CalledProcessError: print(f'{msl}: does not compile (the messages above say <stdin>)', file=sys.stderr, flush=True); raise
