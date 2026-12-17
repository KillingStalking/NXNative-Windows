"""Run the Metal block codec as portable C++ without an Apple GPU or game data."""
import ctypes
import os
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import unittest

try:
    import texture2ddecoder  # pyright: ignore[reportMissingImports]  # optional independent ASTC decoder
except ImportError:
    texture2ddecoder = None

ROOT = Path(__file__).resolve().parents[2]
WRAPPER = r"""
#include "bc_astc.metal"
#ifdef _WIN32
extern "C" { int _fltused=0; }
#define EXPORT extern "C" __declspec(dllexport)
#else
#define EXPORT extern "C"
#endif
EXPORT void run(const uchar *src, uchar *dst, const BCUpload *p, uint depth) {
    // Include spare threads, as in the final GPU threadgroup.
    for (uint z=0; z<depth; ++z)
        for (uint y=0; y<(p->height+3)/4+1; ++y)
            for (uint x=0; x<(p->width+3)/4+1; ++x)
                bc_astc(src,dst,*p,uint3{x,y,z});
}
"""


class BCTextureConversion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = shutil.which("clang++") or (os.name != "nt" and shutil.which("g++"))
        if not compiler:
            raise unittest.SkipTest("requires clang++ or g++")
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        cpp = root / "test.cpp"
        cpp.write_text(WRAPPER, encoding="utf-8")
        lib = root / ("bc.dll" if os.name == "nt" else "bc.so")
        flags = ["-ffreestanding", "-nostdlib", "-Wl,/noentry"] if os.name == "nt" else ["-fPIC"]
        subprocess.run([compiler, "-std=c++14", "-O2", "-shared", *flags, "-I", ROOT / "dm/gfx/msl",
                        cpp, "-o", lib], check=True)
        cls.lib = ctypes.CDLL(str(lib))
        cls.lib.run.restype = None
        cls.lib.run.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint), ctypes.c_uint]
        if os.name == "nt":
            import _ctypes
            cls.addClassCleanup(_ctypes.FreeLibrary, cls.lib._handle)  # pyright: ignore[reportAttributeAccessIssue]  # Windows-only _ctypes.FreeLibrary (stdlib stub bound on Darwin)

    def convert(self, fmt, src, pixel=0, w=4, h=4, depth=1, pitch=16, image=16):
        row = w * pixel if pixel else ((w + 3) // 4) * 16
        size = row * (h if pixel else (h + 3) // 4)
        params = (ctypes.c_uint * 8)(fmt, w, h, pitch, image, row, size, pixel)
        dst = ctypes.create_string_buffer(b"\xcd" * (size * depth + 32))
        self.lib.run(src, dst, params, depth)
        self.assertEqual(dst.raw[size*depth:-1], b"\xcd" * 32)
        return dst.raw[:size*depth]

    def test_astc_blocks(self):
        # Golden blocks checked with an independent ASTC decoder. Includes BC1
        # punch-through and BC3 endpoint ordering after quantization.
        cases = [
            (130, "00f8e007e4e4e4e4", "420001feff01000000000000c6c6c6c6"),
            (130, "0000ffffe4e4e4e4", "42848100042000c2703f703f703f703f"),
            (132, "1032547698badcfe00f8e007e4e4e4e4", "42848120000000c27bd359d16ae24ac0"),
            (134, "70dabb36f82a2253e1d1281686d27eb5", "42846bd99c1001c259dc6f95c792199f"),
            (152, "40ff1f000000fe7f0123456789abcdef", "4284a300000008c2fff7777788888000"),
        ]
        for fmt, src, expected in cases:
            for tag in (fmt, fmt+1):  # sRGB and linear have the same encoded bytes
                with self.subTest(tag=tag, src=src):
                    self.assertEqual(self.convert(tag, bytes.fromhex(src)).hex(), expected)

    def test_signed_and_hdr(self):
        r = bytes.fromhex("8000000000000000")
        g = bytes.fromhex("7f00000000000000")
        self.assertEqual(self.convert(140, r, 1), b"\x80"*16)
        self.assertEqual(self.convert(141, r, 1), b"\x81"*16)
        self.assertEqual(self.convert(142, r+g, 2), b"\x80\x7f"*16)
        self.assertEqual(self.convert(143, r+g, 2), b"\x81\x7f"*16)
        hdr = b"\xe3" + b"\xff"*15
        self.assertEqual(self.convert(150, hdr, 8), bytes.fromhex("5d805d805d80003c")*16)
        self.assertEqual(self.convert(151, hdr, 8), bytes.fromhex("ff7bff7bff7b003c")*16)

    def test_padded_rows_volume_and_mip_tails(self):
        # Two 5x3 BC4 planes, two blocks per row, padding after rows and images.
        blocks = [bytes([v])+bytes(7) for v in range(1, 5)]
        src = blocks[0]+blocks[1]+bytes(16)+blocks[2]+blocks[3]+bytes(16)
        self.assertEqual(self.convert(140, src, 1, 5, 3, 2, 24, 32),
                         b"\1\1\1\1\2"*3 + b"\3\3\3\3\4"*3)
        self.assertEqual(self.convert(140, src, 1, 1, 1), b"\1")
        self.assertEqual(self.convert(130, src, 0, 5, 5, 1, 32, 64),
                         b"".join(self.convert(130, b) for b in blocks))

    @unittest.skipUnless(texture2ddecoder, "optional independent ASTC decoder")
    def test_alpha_plane(self):
        assert texture2ddecoder is not None
        rng = random.Random(18)
        for _ in range(1024):
            src = rng.getrandbits(128).to_bytes(16, "little")
            astc = self.convert(134, src)
            a = texture2ddecoder.decode_astc(astc, 4, 4, 4, 4)[3::4]
            b = texture2ddecoder.decode_bc3(src, 4, 4)[3::4]
            # Half the 4-level weight spacing plus endpoint rounding.
            self.assertLessEqual(max(abs(x-y) for x, y in zip(a, b)), 46)
