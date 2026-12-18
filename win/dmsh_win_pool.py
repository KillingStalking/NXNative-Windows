#!/usr/bin/env python3
"""Windows spawn-based worker pool for dmsh_build.py (zero DMSH_CHAIN impact).

On macOS, dmsh_build.py uses multiprocessing.get_context('fork') so each worker
process runs fin_worker() without Python GIL contention while sharing the parent's
SQLite shader cache via shader_cache.Served. Windows has no fork(), so previously
build_ipa_windows.py forced DMSH_PROCS=0 (all threads in one process).

This module bridges dmsh_build.py's fork-oriented ProcessPoolExecutor call to a
Windows 'spawn' ProcessPoolExecutor + localhost TCP shader_cache.Served without
modifying dmsh_build.py (keeping DMSH_CHAIN unchanged).
"""
import ast
import collections
import concurrent.futures as cf
import ctypes
import inspect
import marshal
import multiprocessing
import os
import pickle
import re
import subprocess
import sys
import threading
from pathlib import Path

_WIN_FORK_SENTINEL = object()
_ORIG_GET_CONTEXT = multiprocessing.get_context
_ORIG_PPE = cf.ProcessPoolExecutor
_INSTALLED = False

# Populated inside each spawned worker process by _win_worker_init()
_WORKER_NS = None


def prewarm_ios():
    """Overlap the verified Metal header with the driver's cache and package scan."""
    if (not os.environ.get('IOSOUT') or os.environ.get('DMSH_PCH') == '0'
            or os.environ.get('DMSH_SOURCE_ONLY') == '1'
            or os.environ.get('DMSH_PROCS') == '0'
            or 0 < len(sys.argv[3:]) < 32):  # small explicit builds can finish entirely from cache
        return
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'dm/ios/tools'))
    import ios_metal
    import dmsh_pch
    # header() serializes requests by convention. The driver's normal call
    # joins the same work before the pool takes its snapshot. A small build
    # using threads also waits on that lock at its first actual Metal compile.
    executor = cf.ThreadPoolExecutor(1)
    executor.submit(dmsh_pch.header, ios_metal.tools()[0] + ios_metal.DEPTH)
    executor.shutdown(wait=False)


def _cross_library(exe, flags):
    """Only substitute the Vulkan SDK's C API for this exact CLI invocation."""
    if os.environ.get('NXW_CROSS_DLL') == '0' or flags != [
            '--msl', '--msl-version', '30200', '--msl-argument-buffers',
            '--msl-texture-buffer-native', '--msl-pad-fragment-output']:
        return None
    exe = Path(exe)
    dll = exe.with_name('spirv-cross-c-shared.dll')
    if not exe.is_absolute() or not dll.is_file():
        return None
    try:
        result = subprocess.run([exe, '--revision'], capture_output=True, timeout=10)
        revision = (result.stdout or result.stderr).strip()
        if result.returncode == 0 and re.fullmatch(rb'Git commit: \S*[0-9a-f]{7,40} Timestamp: \S+', revision):
            return str(dll), revision
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _cross_msl(library, fallback):
    """One SPIRV-Cross DLL per worker, one independent compiler context per shader."""
    if not library:
        return fallback
    path, revision = library
    ptr, ref = ctypes.c_void_p, ctypes.byref
    try:
        api = ctypes.CDLL(path)
        api.spvc_get_commit_revision_and_timestamp.restype = ctypes.c_char_p
        if api.spvc_get_commit_revision_and_timestamp() != revision:
            return fallback
        api.spvc_context_destroy.argtypes = [ptr]
        api.spvc_context_destroy.restype = None
        api.spvc_context_create.argtypes = [ctypes.POINTER(ptr)]
        api.spvc_context_parse_spirv.argtypes = [ptr, ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ptr)]
        api.spvc_context_create_compiler.argtypes = [ptr, ctypes.c_int, ptr, ctypes.c_int, ctypes.POINTER(ptr)]
        api.spvc_compiler_create_compiler_options.argtypes = [ptr, ctypes.POINTER(ptr)]
        api.spvc_compiler_options_set_uint.argtypes = [ptr, ctypes.c_int, ctypes.c_uint]
        api.spvc_compiler_options_set_bool.argtypes = [ptr, ctypes.c_int, ctypes.c_ubyte]
        api.spvc_compiler_install_compiler_options.argtypes = [ptr, ptr]
        api.spvc_compiler_compile.argtypes = [ptr, ctypes.POINTER(ctypes.c_char_p)]
    except (AttributeError, OSError):
        return fallback

    def translate(data):
        ctx, ir, compiler, options, src = ptr(), ptr(), ptr(), ptr(), ctypes.c_char_p()
        if len(data) % 4 or api.spvc_context_create(ref(ctx)):
            return None
        try:
            # spirv_cross_c.h: MSL backend 3, TAKE_OWNERSHIP 1. The MSL
            # options below are VERSION, ARGUMENT_BUFFERS, TEXTURE_BUFFER_NATIVE
            # and PAD_FRAGMENT_OUTPUT_COMPONENTS, in the order checked above.
            msl = 0x08000000
            if (api.spvc_context_parse_spirv(ctx, data, len(data) // 4, ref(ir))
                    or api.spvc_context_create_compiler(ctx, 3, ir, 1, ref(compiler))
                    or api.spvc_compiler_create_compiler_options(compiler, ref(options))
                    or api.spvc_compiler_options_set_uint(options, msl | 17, 30200)
                    or any(api.spvc_compiler_options_set_bool(options, msl | n, 1) for n in (32, 34, 29))
                    or api.spvc_compiler_install_compiler_options(compiler, options)
                    or api.spvc_compiler_compile(compiler, ref(src))):
                return None
            return src.value
        finally:
            api.spvc_context_destroy(ctx)

    enabled = None  # compare the first conversion against the CLI

    def cross(spv, output):
        nonlocal enabled
        if enabled is False:
            return fallback(spv, output)
        source = translate(Path(spv).read_bytes())
        if source is None:
            return fallback(spv, output)  # preserve CLI diagnostics
        if enabled is None:
            result = fallback(spv, output)
            if not result.returncode:
                enabled = Path(output).read_bytes().replace(b'\r\n', b'\n') == source
            return result
        Path(output).write_bytes(source)
        return subprocess.CompletedProcess([path, spv], 0, '', '')
    return cross


# Snapshot only the tables and settings read by fin_worker and its helpers.
# The build driver owns validation, source fingerprints, cache lookup and
# output cleanup. Replaying its top level in every child repeats all that work.
_WORKER_GLOBALS = (
    'BF_WANT', 'BUILD_RT', 'CHAIN', 'CODE_FP', 'FACTS', 'INPUTS', 'IOSOUT', 'IOS_PULL',
    'MAC_LINK', 'MAC_RECORD', 'MAC_RUN', 'METAL_DEPTH', 'OUT_KEY', 'PAIRS', 'RT_KEYS',
    'SG_BUILTINS', 'SG_OPS', 'SOURCE_ONLY', 'SPIRV_CROSS', 'STAGE', 'STAGE_DIR',
    'STAMP_BEFORE', 'TARGETS', 'TF_SLOT', 'XC', 'XLATE', 'cache_hits', 'digests',
    'dm_dir', 'loc', 'out', 'pc_of', 'rule_fps', 'w', 'want',
)


def _worker_code(path):
    """Compile the driver's imports and definitions once for this spawn pool."""
    tree = ast.parse(Path(path).read_text(encoding='utf-8'), filename=path)
    tree.body = [node for node in tree.body if isinstance(
        node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.ClassDef))]
    return marshal.dumps(compile(tree, path, 'exec'))


def _win_worker_init(init_pkl_path):
    """Initialize a spawned Windows worker with the parent's read-only tables."""
    global _WORKER_NS
    with open(init_pkl_path, 'rb') as f:
        init = pickle.load(f)

    sys.argv[:] = init['argv']
    for p in init['sys_path']:
        if p and p not in sys.path:
            sys.path.insert(0, p)

    import dmsh_mtlcache
    import dmsh_pch
    import shader_cache

    remote = shader_cache.BufferedRemote.connect(init['serve_info'])
    dmsh_pch._headers.update(init['pch_headers'])
    dmsh_pch._frontends.update(init['pch_frontends'])
    dmsh_pch._pch_flags.update(init.get('pch_flags', {}))
    ns = init['globals']
    ns.update(__file__=init['dmsh_build_path'], __name__='_dmsh_build_win_worker', STORE=remote)
    # spawn always uses this build's interpreter. The code lives only in
    # the pool's temporary pickle and never goes into the shader cache.
    exec(marshal.loads(init['code']), ns)
    if ns['IOSOUT']:
        import ios_metal
        ns['ios_metal'] = ios_metal
        ios_metal._tools.update(init['ios_tools'])
    ns['cross_msl'] = _cross_msl(init['cross_library'], ns['cross_msl'])

    ns['OLD_IMAGE'] = {k: ns['romfs'].Path(v) for k, v in init['old_image'].items()}
    if ns['SOURCE_ONLY']:
        ns['MTL'] = ns['SourceOutputs']()
    else:
        targets = {'mac': ('macosx', ns['MAC_RECORD'], ns['mac_compile'])}
        if ns['IOSOUT']:
            targets['ios'] = ('iphoneos', ns['ios_metal'].RECORD, ns['ios_metal'].compile)
        ns['MTL'] = dmsh_mtlcache.Cache(remote, targets, ns['w'], ident=init['ident'])

    ns['PROGRESS'] = None
    ns['_prog'] = {'t': 0.0, 'lock': threading.Lock()}
    ns['_prog_step'] = ''
    ns['keys'] = ()
    ns['NMISS'] = 0
    ns['packs'] = {}
    ns['packs_lock'] = threading.Lock()
    ns['jobs'] = {}
    ns['c1s'] = {}
    ns['xerr'] = {}
    for counter in ('PRE_STATS', 'VIN_STATS', 'PULL_STATS', 'BC_STATS', 'SIDE_STATS', 'BF_STATS'):
        ns[counter] = collections.Counter()
    ns['DONE'] = collections.Counter()
    ns['COUNTERS'] = (
        ns['PRE_STATS'], ns['VIN_STATS'], ns['PULL_STATS'],
        ns['BC_STATS'], ns['SIDE_STATS'], ns['BF_STATS'], ns['MTL'].stats,
    )
    _WORKER_NS = ns


def _win_worker_noop():
    return 0


def _win_worker_fin(key, wb, job, err):
    assert _WORKER_NS is not None
    return _WORKER_NS['fin_worker'](key, wb, job, err)


class _WarmupFuture:
    def __init__(self, futs, blocking=True):
        self._futs = futs
        self._blocking = blocking

    def result(self, timeout=None):
        if not self._blocking:
            return 0
        last = 0
        for f in self._futs:
            last = f.result(timeout=timeout)
        return last


class _WinSpawnPool:
    """Drop-in ProcessPoolExecutor shim for dmsh_build.py on Windows."""

    def __init__(self, max_workers, caller_globals):
        self._max_workers = max(1, int(max_workers))
        self._g = caller_globals
        self._real = None
        self._pkl_path = None
        self._warmup = None
        # dmsh_build has already sized BATCH and the finishing pool. Its next
        # NJ controls how many .NET translators divide each batch. Four jobs
        # per process spend too much time loading the CLR, while a single
        # translator stalls batch 0 on 8+ thread CPUs. Give each translator
        # ~16 jobs (2-4 parallel translators) while keeping Metal fully parallel.
        self._jobs = caller_globals['NJ']
        caller_globals['NJ'] = max(1, min(4, self._jobs // 4))

    def _ensure_started(self):
        if self._real is not None:
            return
        g = self._g
        served = g['SERVED']
        dmsh_pch = g['dmsh_pch']
        win_dir = str(Path(__file__).resolve().parent)
        gfx_tools = str(Path(g['__file__']).resolve().parent)
        dm_tools = str(Path(gfx_tools).parent.parent / 'tools')
        ios_tools = str(Path(gfx_tools).parent.parent / 'ios/tools')

        init_data = {
            'dmsh_build_path': os.path.abspath(g['__file__']),
            'argv': list(sys.argv),
            'sys_path': [win_dir, gfx_tools, dm_tools, ios_tools],
            'serve_info': served.connect_info(),
            'cross_library': _cross_library(g['SPIRV_CROSS'], g['XC']) if g['NMISS'] else None,
            'code': _worker_code(g['__file__']),
            'globals': {name: g[name] for name in _WORKER_GLOBALS},
            'ios_tools': dict(g['ios_metal']._tools) if g['IOSOUT'] else {},
            'ident': None if g['SOURCE_ONLY'] else g['MTL'].ident,
            'old_image': {k: str(v) for k, v in g.get('OLD_IMAGE', {}).items()},
            'pch_headers': dict(dmsh_pch._headers),
            'pch_frontends': dict(dmsh_pch._frontends),
            'pch_flags': dict(dmsh_pch._pch_flags),
        }
        self._pkl_path = os.path.join(g['w'], '_win_worker_init.pkl')
        with open(self._pkl_path, 'wb') as f:
            pickle.dump(init_data, f, protocol=pickle.HIGHEST_PROTOCOL)

        self._real = _ORIG_PPE(
            max_workers=self._max_workers,
            mp_context=_ORIG_GET_CONTEXT('spawn'),
            initializer=_win_worker_init,
            initargs=(self._pkl_path,),
        )

    def _submit_safe(self, fn, *args, **kwargs):
        # Prevent multiprocessing.spawn from importing dmsh_build.py as __mp_main__ (which would re-run the build!)
        main_mod = sys.modules.get('__main__')
        sys.modules['__main__'] = sys.modules[__name__]
        try:
            assert self._real is not None
            return self._real.submit(fn, *args, **kwargs)
        finally:
            if main_mod is not None:
                sys.modules['__main__'] = main_mod

    def submit(self, fn, *args, **kwargs):
        self._ensure_started()
        if fn is int and not args and not kwargs:
            # Spawn all worker processes now without blocking batch 0 translation:
            # Windows uses spawn (not fork) and Served is already listening, so
            # workers initialize in parallel while dmsh_xlate runs on batch 0.
            self._warmup = [self._submit_safe(_win_worker_noop) for _ in range(self._max_workers)]
            return _WarmupFuture(self._warmup, blocking=False)
        if getattr(fn, '__name__', None) == 'fin_worker':
            return self._submit_safe(_win_worker_fin, *args)
        return self._submit_safe(fn, *args, **kwargs)

    def shutdown(self, wait=True, *, cancel_futures=False):
        self._g['NJ'] = self._jobs   # mesh libraries use the original concurrency
        if self._real is not None:
            self._real.shutdown(wait=wait, cancel_futures=cancel_futures)
            self._real = None
        served = self._g.get('SERVED')
        if served is not None and hasattr(served, 'close'):
            served.close()
        if self._pkl_path:
            try:
                os.unlink(self._pkl_path)
            except OSError:
                pass
            self._pkl_path = None


def install():
    """Install Windows spawn-pool hooks before own_compilers.py runs dmsh_build.py."""
    global _INSTALLED
    if os.name != 'nt' or _INSTALLED:
        return
    _INSTALLED = True

    def _get_context(method=None):
        if method == 'fork':
            return _WIN_FORK_SENTINEL
        return _ORIG_GET_CONTEXT(method)

    def _ppe(max_workers=None, mp_context=None, initializer=None, initargs=(), **kwargs):
        if mp_context is _WIN_FORK_SENTINEL:
            frame = inspect.currentframe()
            caller_g = frame.f_back.f_globals if frame and frame.f_back else {}
            # A large restore still runs the Python side-library rewrites and
            # stages every shader. Only small restores finish faster in threads.
            nmiss = caller_g.get('NMISS')
            if isinstance(nmiss, int) and nmiss < 32 and len(caller_g['keys']) < 256:
                served = caller_g.get('SERVED')
                if served is not None and hasattr(served, 'close'):
                    served.close()
                return None
            return _WinSpawnPool(max_workers or os.cpu_count() or 1, caller_g)
        return _ORIG_PPE(max_workers=max_workers, mp_context=mp_context, initializer=initializer, initargs=initargs, **kwargs)

    multiprocessing.get_context = _get_context
    cf.ProcessPoolExecutor = _ppe
