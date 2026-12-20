#!/usr/bin/env python3
"""Tests for exception-free ASTIR switch lowering (O(1) dict dispatch) and
flag-based loop-crossing goto lowering (1, 2, 3 nested loops)."""
import os
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASTIR_TCC = ROOT / "astir-tcc"
ELF_RUN = ROOT / "tools" / "elf_run.py"
TCC_INC = ROOT / "include"


def find_libpy_inc() -> Path:
    env = os.environ.get("LIBPY_ROOT")
    if env:
        p = Path(env) / "libpy" / "include"
        if p.is_dir():
            return p
    for cand in [ROOT.parent / "libpy_repo" / "libpy" / "include", ROOT / "libpy" / "include"]:
        if cand.is_dir():
            return cand
    raise RuntimeError("libpy/include not found")


LIBPY_INC = find_libpy_inc()


def extract_pycode(epath: Path) -> str:
    data = epath.read_bytes()
    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    shstr_off = struct.unpack_from("<Q", data, e_shoff + e_shstrndx * e_shentsize + 24)[0]
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        sh_name = struct.unpack_from("<I", data, off)[0]
        end = data.index(b"\x00", shstr_off + sh_name)
        if data[shstr_off + sh_name : end] == b".pycode":
            foff, fsz = struct.unpack_from("<QQ", data, off + 24)
            return data[foff : foff + fsz].decode("utf-8", "replace")
    return ""


def check_vs_gcc(name: str, src: str, forbid_exc: bool = True):
    with tempfile.TemporaryDirectory(prefix=f"astir_opt_{name}_") as td:
        td_p = Path(td)
        cpath = td_p / f"{name}.c"
        cpath.write_text(src)

        gcc_bin = td_p / f"{name}_gcc"
        gp = subprocess.run(["gcc", "-O0", "-w", str(cpath), "-o", str(gcc_bin)],
                            capture_output=True, text=True)
        assert gp.returncode == 0, f"gcc compile failed for {name}:\n{gp.stderr}"
        gr = subprocess.run([str(gcc_bin)], capture_output=True, text=True)

        astir_elf = td_p / f"{name}_astir.elf"
        ap = subprocess.run(
            [str(ASTIR_TCC), "-nostdinc", f"-I{TCC_INC}", f"-I{LIBPY_INC}", str(cpath), "-o", str(astir_elf)],
            capture_output=True, text=True,
        )
        assert ap.returncode == 0, f"astir compile failed for {name}:\n{ap.stderr}"
        ar = subprocess.run([sys.executable, str(ELF_RUN), str(astir_elf)], capture_output=True, text=True)

        assert ar.returncode == gr.returncode, (
            f"{name}: rc mismatch astir={ar.returncode} gcc={gr.returncode}\n"
            f"astir stderr: {ar.stderr}"
        )
        assert ar.stdout == gr.stdout, (
            f"{name}: stdout mismatch\nASTIR: {ar.stdout!r}\nGCC:   {gr.stdout!r}"
        )

        pycode = extract_pycode(astir_elf)
        if forbid_exc:
            assert not re.search(r"\braise _G_", pycode), f"{name}: found raise _G_ in pycode:\n{pycode}"
            assert not re.search(r"\bexcept _G_", pycode), f"{name}: found except _G_ in pycode:\n{pycode}"
        print(f"  PASS {name} (rc={ar.returncode}, 0 _G_ exceptions)")


def test_switch_comprehensive():
    src = r"""
#include <stdio.h>

enum Color { COL_RED = 10, COL_GREEN = 20, COL_BLUE = 30 };

static int sw_fallthrough_and_default_pos(int x) {
    int r = 0;
    /* default at beginning, fallthrough into case 1 */
    switch (x) {
    default:
        r += 100;
    case 1:
    case 2:
        r += 10;
        break;
    case 3:
        r += 30;
        /* fallthrough */
    case 4:
        r += 4;
        break;
    }
    /* default in the middle */
    switch (x) {
    case 1:
        r += 1;
        break;
    default:
        r += 200;
        /* fallthrough into case 2 */
    case 2:
        r += 2;
        break;
    case 3:
        r += 3;
        break;
    }
    /* no default */
    switch (x) {
    case 1: r += 7; break;
    case 2: r += 8; break;
    }
    return r;
}

static int sw_nested(int a, int b) {
    int r = 0;
    switch (a) {
    case 0:
        switch (b) {
        case 0: r = 11; break;
        case 1: r = 12; /* fallthrough */
        default: r += 100; break;
        }
        r += 1000;
        break;
    case 1:
        switch (b) {
        case 0: return 777;
        default: r = 22; break;
        }
        break;
    default:
        r = 99;
        break;
    }
    return r;
}

static int sw_in_loop_continue_break(int n) {
    int s = 0;
    for (int i = 0; i < n; i++) {
        switch (i % 5) {
        case 0:
            s += 1;
            continue; /* continue outer for */
        case 1:
            /* nested switch continue outer for */
            switch (i & 1) {
            case 1:
                s += 2;
                continue;
            default:
                s += 3;
                break;
            }
            s += 1000; /* must not run when inner switch continued */
            break;
        case 2:
            s += 10;
            break; /* break switch only */
        case 3:
            if (i > 7) return s + 500;
            s += 20;
            break;
        default:
            s += 30;
            break;
        }
        s += 100; /* skipped on continue */
    }
    return s;
}

static int sw_goto_out_and_in(int x) {
    int r = 0;
    switch (x) {
    case 0:
        r += 1;
        goto out_sw;
    case 1:
        r += 2;
        goto in_sw;
    case 2:
        r += 4;
    in_sw:
        r += 8;
        break;
    default:
        r += 16;
        break;
    }
    r += 100;
out_sw:
    return r;
}

static int g_side = 0;
static int bump(int v) { g_side += v; return v; }

static int sw_empty_and_types(long long ll, unsigned long long ull, char ch, enum Color col) {
    int r = 0;
    switch (bump(5)) { }
    switch (ll) {
    case -5000000000LL: r += 1; break;
    case 5000000000LL:  r += 2; break;
    default:            r += 3; break;
    }
    switch (ull) {
    case 10000000000000000000ULL: r += 10; break;
    case 18446744073709551615ULL: r += 20; break;
    default:                      r += 30; break;
    }
    switch (ch) {
    case 'a': r += 100; break;
    case 'z': r += 200; break;
    default:  r += 300; break;
    }
    switch (col) {
    case COL_RED:   r += 1000; break;
    case COL_GREEN: r += 2000; break;
    case COL_BLUE:  r += 3000; break;
    }
    return r + g_side;
}

static int sw_gnu_ranges(int x) {
    int r = 0;
    switch (x) {
    case -5 ... -1: r = 10; break;
    case 0:         r = 20; break;
    case 1 ... 9:   r = 30; /* fallthrough */
    case 10:        r += 1; break;
    default:        r = 99; break;
    }
    return r;
}

int main(void) {
    for (int x = 0; x <= 5; x++)
        printf("ft(%d)=%d\n", x, sw_fallthrough_and_default_pos(x));
    printf("nest=%d,%d,%d,%d,%d\n",
           sw_nested(0, 0), sw_nested(0, 1), sw_nested(1, 0), sw_nested(1, 1), sw_nested(2, 0));
    printf("loop=%d,%d\n", sw_in_loop_continue_break(6), sw_in_loop_continue_break(12));
    printf("goto=%d,%d,%d,%d\n",
           sw_goto_out_and_in(0), sw_goto_out_and_in(1), sw_goto_out_and_in(2), sw_goto_out_and_in(9));
    int t1 = sw_empty_and_types(-5000000000LL, 10000000000000000000ULL, 'a', COL_GREEN);
    int t2 = sw_empty_and_types(5000000000LL, 18446744073709551615ULL, 'z', COL_BLUE);
    printf("types=%d,%d\n", t1, t2);
    printf("rng=%d,%d,%d,%d,%d,%d\n",
           sw_gnu_ranges(-3), sw_gnu_ranges(0), sw_gnu_ranges(5),
           sw_gnu_ranges(10), sw_gnu_ranges(11), sw_gnu_ranges(-10));
    return 0;
}
"""
    check_vs_gcc("switch_comprehensive", src)


def test_goto_loop_crossing_1_2_3_levels():
    src = r"""
#include <stdio.h>

static int fwd_1_2_3(int a, int b, int c) {
    int s = 0;
    /* 1-level while */
    int i = 0;
    while (i < 5) {
        s += i;
        if (i == a) goto after1;
        i++;
    }
    s += 1000;
after1:
    /* 2-level for + do-while with normal break/continue */
    for (int x = 0; x < 4; x++) {
        int y = 0;
        do {
            y++;
            if (y == 2) continue;
            s += x * 10 + y;
            if (x == a && y == b) goto after2;
            if (y == 3) break;
        } while (y < 5);
        s += 50;
    }
    s += 2000;
after2:
    /* 3-level for + while + do-while */
    for (int p = 0; p < 3; p++) {
        int q = 0;
        while (q < 3) {
            int r = 0;
            do {
                s += p * 100 + q * 10 + r;
                if (p == a && q == b && r == c) goto after3;
                r++;
            } while (r < 3);
            q++;
        }
    }
    s += 3000;
after3:
    return s;
}

static int bwd_1_2_3(int limit) {
    int s = 0;
    int round = 0;
    /* 1-level backward */
r1:
    round++;
    for (int i = 0; i < 4; i++) {
        s += i;
        if (i == 2 && round < limit) goto r1;
    }
    /* 2-level backward + forward in same nest */
    int r2_cnt = 0;
r2:
    r2_cnt++;
    for (int i = 0; i < 3; i++) {
        int j = 0;
        while (j < 3) {
            j++;
            if (j == 2 && i == 0) continue;
            s += i * 5 + j;
            if (i == 1 && j == 2 && r2_cnt < 2) goto r2;
            if (i == 2 && j == 1 && r2_cnt >= 2) goto done2;
        }
    }
    s += 777;
done2:
    /* 3-level backward + forward with normal break */
    int r3_cnt = 0;
r3:
    r3_cnt++;
    for (int i = 0; i < 3; i++) {
        for (int j = 0; j < 3; j++) {
            int k = 0;
            do {
                s += i + j + k + r3_cnt;
                if (i == 0 && j == 1 && k == 1 && r3_cnt < 3) goto r3;
                if (i == 1 && j == 2 && k == 0 && r3_cnt == 3) goto done3;
                if (k == 2) break;
                k++;
            } while (k < 4);
        }
    }
    s += 999;
done3:
    return s;
}

int main(void) {
    printf("fwd=%d,%d,%d,%d\n",
           fwd_1_2_3(1, 1, 1), fwd_1_2_3(2, 3, 2), fwd_1_2_3(9, 9, 9), fwd_1_2_3(0, 1, 2));
    printf("bwd=%d,%d,%d\n", bwd_1_2_3(1), bwd_1_2_3(2), bwd_1_2_3(3));
    return 0;
}
"""
    check_vs_gcc("goto_loop_crossing_1_2_3", src)



def test_multi_tu_switch_and_goto_isolation():
    """Verify per-TU uniqueness of _SWT_<tu_hash>_<id> tables and isolation of
    identically named static functions with switch + loop-crossing goto (_gf)
    across single-command, separate -c (both link orders), and .a via tcc_ar.py."""
    tcc_ar = ROOT / "tools" / "tcc_ar.py"

    # Case 1: exact reproducer from bugreport v1 (a.c, b.c, m.c -> rc == 132)
    a_c = """
static int v = 10;
static int sw(int x){ switch(x){ case 1: return 100; case 2: return 200; } return 0; }
int fa(void){ return v + sw(1); }
"""
    b_c = """
static int v = 20;
static int sw(int x){ switch(x){ case 5: return 1; case 7: return 2; case 9: return 3; } return 9; }
int fb(void){ return v + sw(7); }
"""
    m_c = """
int fa(void); int fb(void);
int main(void){ return fa() + fb(); }
"""

    def run_multi_tu_case(name, files, order1, order2, lib_objs, main_obj, extra_inc=False):
        with tempfile.TemporaryDirectory(prefix=f"astir_multitu_{name}_") as td:
            td_p = Path(td)
            for fname, content in files.items():
                (td_p / fname).write_text(content)

            c_sources = [str(td_p / f) for f in files if f.endswith(".c")]
            gcc_bin = td_p / f"{name}_gcc"
            gp = subprocess.run(["gcc", "-O0", "-w"] + (["-I", str(td_p)] if extra_inc else []) +
                                c_sources + ["-o", str(gcc_bin)],
                                capture_output=True, text=True)
            assert gp.returncode == 0, f"{name}: gcc compile failed:\n{gp.stderr}"
            gr = subprocess.run([str(gcc_bin)], capture_output=True, text=True)

            inc_flags = ["-I", str(TCC_INC), "-I", str(LIBPY_INC)]
            if extra_inc:
                inc_flags += ["-I", str(td_p)]

            # Compile each .c to .o separately
            for f in files:
                if f.endswith(".c"):
                    obj = td_p / (Path(f).stem + ".o")
                    cp = subprocess.run([str(ASTIR_TCC)] + inc_flags + ["-c", f, "-o", str(obj)],
                                        cwd=str(td_p), capture_output=True, text=True)
                    assert cp.returncode == 0, f"{name}: -c {f} failed:\n{cp.stderr}"

            # Build .a via tools/tcc_ar.py
            lib_a = td_p / f"lib{name}.a"
            ap = subprocess.run([sys.executable, str(tcc_ar), "rcs", str(lib_a)] +
                                [str(td_p / o) for o in lib_objs],
                                capture_output=True, text=True)
            assert ap.returncode == 0, f"{name}: tcc_ar failed:\n{ap.stderr}"

            modes = [
                ("single_cmd", [f for f in files if f.endswith(".c")]),
                ("sep_order1", order1),
                ("sep_order2", order2),
                ("archive_a", [main_obj, str(lib_a)]),
            ]
            for mode, inputs in modes:
                ebin = td_p / f"{name}_{mode}.elf"
                lp = subprocess.run([str(ASTIR_TCC)] + inc_flags + inputs + ["-o", str(ebin)],
                                    cwd=str(td_p), capture_output=True, text=True)
                assert lp.returncode == 0, f"{name}/{mode}: link failed:\n{lp.stderr}"

                pycode = extract_pycode(ebin)
                assert not re.search(r"_L[0-9A-F]{8}_", pycode), (
                    f"{name}/{mode}: legacy filename-hash _L<8hex>_ found in .pycode!"
                )
                assert not re.search(r"_O\d+_", pycode), (
                    f"{name}/{mode}: legacy _O<n>_ prefix found in .pycode!"
                )
                assert "~" not in pycode, (
                    f"{name}/{mode}: unexpanded '~' marker found in final .pycode!"
                )
                assert "raise _G_" not in pycode and "except _G_" not in pycode, (
                    f"{name}/{mode}: unexpected _G_ exception in .pycode!"
                )
                swt_defs = re.findall(r"^(_u\d+__SWT_\d+)\s*=", pycode, re.M)
                assert len(swt_defs) >= 2 and len(swt_defs) == len(set(swt_defs)), (
                    f"{name}/{mode}: bad/duplicate _u<n>__SWT_ definitions in .pycode: {swt_defs}"
                )

                rr = subprocess.run([sys.executable, str(ELF_RUN), str(ebin)],
                                    capture_output=True, text=True)
                assert rr.returncode == gr.returncode and rr.stdout == gr.stdout, (
                    f"{name}/{mode}: mismatch vs gcc!\n"
                    f"gcc rc={gr.returncode} out={gr.stdout!r}\n"
                    f"astir rc={rr.returncode} out={rr.stdout!r}"
                )

    run_multi_tu_case(
        "bugreport_abm",
        {"a.c": a_c, "b.c": b_c, "m.c": m_c},
        order1=["a.o", "b.o", "m.o"],
        order2=["b.o", "a.o", "m.o"],
        lib_objs=["a.o", "b.o"],
        main_obj="m.o",
    )

    # Case 2: two TUs with identically named static functions containing switch,
    # loop-crossing goto (_gf forward & backward), and a shared header static inline switch
    shared_h = """
static inline int hdr_sw(int x) {
    switch (x) {
        case 10: return 11;
        case 20: return 22;
        default: return 33;
    }
}
"""
    u1_c = """
#include "shared_sw.h"
static int worker(int n) {
    int acc = 0, round = 0;
again:
    round++;
    for (int i = 0; i < 4; i++) {
        for (int j = 0; j < 4; j++) {
            switch (i * 4 + j) {
                case 0: acc += 1; break;
                case 5: acc += 50; if (round < 2) goto again; break;
                case 9: acc += 90; if (n == 1) goto out; break;
                default: acc += 2; break;
            }
        }
    }
    acc += 1000;
out:
    return acc + hdr_sw(10);
}
int run_u1(int n) { return worker(n); }
"""
    u2_c = """
#include "shared_sw.h"
static int worker(int n) {
    int acc = 0, round = 0;
again:
    round++;
    for (int i = 0; i < 3; i++) {
        int j = 0;
        while (j < 3) {
            j++;
            switch (i * 3 + j) {
                case 1: acc += 7; break;
                case 4: acc += 40; if (round < 2) goto again; break;
                case 8: acc += 80; if (n == 2) goto out; break;
                default: acc += 3; break;
            }
        }
    }
    acc += 2000;
out:
    return acc + hdr_sw(20);
}
int run_u2(int n) { return worker(n); }
"""
    drv_c = r"""
#include <stdio.h>
int run_u1(int n);
int run_u2(int n);
int main(void) {
    printf("u1=%d,%d u2=%d,%d\n", run_u1(0), run_u1(1), run_u2(0), run_u2(2));
    return 0;
}
"""
    run_multi_tu_case(
        "static_sw_goto_tu",
        {"shared_sw.h": shared_h, "u1.c": u1_c, "u2.c": u2_c, "drv.c": drv_c},
        order1=["u1.o", "u2.o", "drv.o"],
        order2=["u2.o", "u1.o", "drv.o"],
        lib_objs=["u1.o", "u2.o"],
        main_obj="drv.o",
        extra_inc=True,
    )
    print("  [PASS] multi_tu_switch_and_goto_isolation (4 build modes x 2 suites, 0 _G_, unique _SWT_)")


if __name__ == "__main__":
    print("Running test_astir_goto_switch_opt...")
    test_switch_comprehensive()
    test_goto_loop_crossing_1_2_3_levels()
    test_multi_tu_switch_and_goto_isolation()
    print("ALL test_astir_goto_switch_opt PASSED")
