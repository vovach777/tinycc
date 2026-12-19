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
        ar = subprocess.run(["python3", str(ELF_RUN), str(astir_elf)], capture_output=True, text=True)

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


if __name__ == "__main__":
    print("Running test_astir_goto_switch_opt...")
    test_switch_comprehensive()
    test_goto_loop_crossing_1_2_3_levels()
    print("ALL test_astir_goto_switch_opt PASSED")
