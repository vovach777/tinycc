#!/usr/bin/env python3
"""Tests for ASTIR fast-float default (FLT_EVAL_METHOD==1) and -fstrict-float."""

import os
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TCC = str(ROOT / "astir-tcc")
ELFRUN = [sys.executable, str(ROOT / "tools" / "elf_run.py")]


def run_case(td, name, src, flags=()):
    cpath = os.path.join(td, f"{name}.c")
    elf = os.path.join(td, f"{name}.elf")
    with open(cpath, "w") as f:
        f.write(src)
    subprocess.run([TCC, *flags, cpath, "-o", elf], check=True)
    t0 = time.perf_counter()
    r = subprocess.run(ELFRUN + [elf], capture_output=True, text=True)
    dt = time.perf_counter() - t0
    assert not r.stderr.strip(), f"{name} stderr: {r.stderr}"
    return r.returncode, dt, elf


def extract_pycode(elf):
    with open(elf, "rb") as f:
        data = f.read()
    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    shstr_off = struct.unpack_from("<Q", data, e_shoff + e_shstrndx * e_shentsize + 24)[0]
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        sh_name = struct.unpack_from("<I", data, off)[0]
        end = data.index(b"\x00", shstr_off + sh_name)
        name = data[shstr_off + sh_name : end].decode()
        if name == ".pycode":
            s_off, s_sz = struct.unpack_from("<QQ", data, off + 24)
            return data[s_off : s_off + s_sz].decode()
    return ""


def main():
    with tempfile.TemporaryDirectory() as td:
        # 1. Default fast-float: special literals, builtins, /+-0.0 literal, observation narrowing
        src1 = r'''
int main(void) {
    double inf_p = __builtin_inf();
    double inf_n = -__builtin_inf();
    double nan_v = __builtin_nan("");
    float finf = __builtin_inff();
    float fnan = __builtin_nanf("");
    double hv = __builtin_huge_val();
    double d_p0 = 1.0 / 0.0;
    double d_n0 = 1.0 / (-0.0);
    double d_np0 = (-1.0) / 0.0;
    double d_nn0 = (-1.0) / (-0.0);
    double d_nan = 0.0 / 0.0;
    if (!(inf_p > 1e300 && inf_n < -1e300 && nan_v != nan_v)) return 1;
    if (!(finf > 1e30f && fnan != fnan && hv > 1e300)) return 2;
    if (!(d_p0 > 1e300 && d_n0 < -1e300 && d_np0 < -1e300 && d_nn0 > 1e300 && d_nan != d_nan)) return 3;
    /* Observation points: st_f32 and explicit (float) cast */
    float mem = 1e30f * 1e30f;
    float arr[1];
    arr[0] = mem;
    unsigned int bits = *(unsigned int *)&arr[0];
    if (bits != 0x7f800000u) return 4;
    double d = 0.1;
    float c = (float)d;
    float c2 = c;
    unsigned int cbits = *(unsigned int *)&c2;
    if (cbits != 0x3dcccccdU) return 5;
    return 42;
}
'''
        rc1, _, _ = run_case(td, "fast_literals", src1, flags=("-ffast-float",))
        assert rc1 == 42, f"fast_literals expected 42, got {rc1}"
        print("PASS 1: fast-float literals, builtins, /+-0.0, st_f32 & explicit (float) cast (rc=42)")

        # 2. -fstrict-float: runtime /+-0.0 & per-op f32 rounding
        src2 = r'''
static double pz(void) { return 0.0; }
static double nz(void) { return -0.0; }
int main(void) {
    double a = 1.0 / pz();
    double b = 1.0 / nz();
    double c = (-1.0) / pz();
    double d = (-1.0) / nz();
    double e = 0.0 / pz();
    if (!(a > 1e300 && b < -1e300 && c < -1e300 && d > 1e300 && e != e)) return 1;
    float x = 1.0f / 3.0f;
    float arr[1];
    arr[0] = x;
    if (x != arr[0]) return 2;
    float ov = 1e30f * 1e30f;
    if (!(ov > 1e30f && ov == __builtin_inff())) return 3;
    return 42;
}
'''
        rc2, _, _ = run_case(td, "strict_fp", src2, flags=("-fstrict-float",))
        assert rc2 == 42, f"strict_fp expected 42, got {rc2}"
        print("PASS 2: -fstrict-float runtime /+-0.0 & per-op f32 rounding (rc=42)")

        # 3. Codegen check: 0 f32() calls in hot float loop under default fast-float
        src3 = r'''
static float bench(int n) {
    float s = 0.0f;
    float x = 1.00001f;
    int i;
    for (i = 0; i < n; i++) {
        s = s + x * 0.5f - 0.25f;
    }
    return s;
}
int main(void) {
    float r = bench(100000);
    return (r > 20000.0f) ? 42 : 1;
}
'''
        rc_def, t_def, elf_def = run_case(td, "bench_def", src3)
        rc_fast, t_fast, elf_fast = run_case(td, "bench_fast", src3, flags=("-ffast-float",))
        py_def = extract_pycode(elf_def)
        py_fast = extract_pycode(elf_fast)
        assert "f32(" in py_def, "default mode should emit f32() calls for C99 precision"
        assert "f32(" not in py_fast, f"-ffast-float should have 0 f32() calls:\n{py_fast}"
        assert rc_def == 42 and rc_fast == 42
        print(f"PASS 3: hot float loop (-ffast-float 0 f32() {t_fast:.3f}s vs default {t_def:.3f}s, {t_def/t_fast:.2f}x faster)")
        print("ALL test_astir_float TESTS PASSED!")


if __name__ == "__main__":
    main()
