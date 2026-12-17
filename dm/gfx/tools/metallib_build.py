"""Shared Metal .air compilation and .metallib linking pipeline for GL and Vulkan shader toolchains."""
import concurrent.futures as cf, os, subprocess, sys


def _red(msg):
    sys.exit('[RED] ' + msg)


def link_metallib(sdk, airs, lib, cwd=None, run=subprocess.run):
    """Link .air files into lib, chunking on Windows if the command line would exceed CreateProcess's 32 KB limit."""
    rels = [os.path.relpath(x, cwd) for x in airs] if cwd else list(airs)
    if os.name == 'nt' and sum(len(x) + 1 for x in rels) > 26000 and len(rels) > 2:
        parts = []
        batch, blen = [], 0
        try:
            for r in rels:
                if batch and blen + len(r) + 1 > 24000:
                    p = f'{lib}.part{len(parts)}.metallib'
                    run(['xcrun', '-sdk', sdk, 'metallib', *batch, '-o', os.path.abspath(p)], check=True, cwd=cwd)
                    parts.append(os.path.abspath(p)); batch, blen = [], 0
                batch.append(r); blen += len(r) + 1
            if batch:
                p = f'{lib}.part{len(parts)}.metallib'
                run(['xcrun', '-sdk', sdk, 'metallib', *batch, '-o', os.path.abspath(p)], check=True, cwd=cwd)
                parts.append(os.path.abspath(p))
            link_metallib(sdk, parts, lib, cwd=None, run=run)
        finally:
            for p in parts:
                try: os.unlink(p)
                except OSError: pass
        return
    run(['xcrun', '-sdk', sdk, 'metallib', *rels, '-o', os.path.abspath(lib)], check=True, cwd=cwd)


def build_metallib(msls, out, sdk, extra, lib_name, run=subprocess.run, use_pch=True, on_error=_red):
    """Compile MSL sources to .air in parallel and link them into <out>/<lib_name>."""
    import dmsh_pch
    os.makedirs(out, exist_ok=True)
    metal_cmd = ['xcrun', '-sdk', sdk, 'metal', '-c', '-fpreserve-invariance', '-fwrapv', *extra]

    def comp(m):
        a = m[:-6] + f'.{sdk}.air'
        # -fwrapv: signed integer overflow wraps, as GLSL's and SPIR-V's integer arithmetic does; in MSL it is undefined and the compiler folds around it (dmsh_chain.py MAC_METAL)
        if use_pch:
            try:
                dmsh_pch.compile(metal_cmd, m, a)
            except subprocess.CalledProcessError as e:
                err = e.stderr.decode('utf-8', 'replace') if isinstance(e.stderr, bytes) else (e.stderr or '')
                on_error(f'{m}: metal compile failed: {err.strip()[:400]}')
        else:
            r = run([*metal_cmd, m, '-o', a], capture_output=True, text=True)
            if r.returncode:
                on_error(f'{m}: metal compile failed: {(r.stderr or "").strip()[:400]}')
        return a

    with cf.ThreadPoolExecutor(os.cpu_count()) as ex:
        airs = list(ex.map(comp, msls))
    lib = os.path.join(out, lib_name)
    # relative to their common folder: thousands of absolute paths under a long work folder pass ARG_MAX (1 MB on macOS) and xcrun fails with E2BIG
    base = os.path.commonpath([os.path.dirname(x) for x in airs])
    link_metallib(sdk, airs, lib, cwd=base, run=run)
    return lib
