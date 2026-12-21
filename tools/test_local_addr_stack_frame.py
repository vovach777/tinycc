#!/usr/bin/env python3
"""Tests for ASTIR/PCCIR per-module heap-allocated fast stack, -Wl,-stack=N (PT_GNU_STACK),
and -fastir-stack-mirror (BUGREPORT local_addr_heap_frame_v1 + answer v1)."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
ASTIR_TCC = ROOT / "astir-tcc"
PCCIR_TCC = ROOT / "pccir-tcc"
ELF_RUN = TOOLS / "elf_run.py"

sys.path.insert(0, str(TOOLS))
import crt0  # noqa: E402
import elf_ir  # noqa: E402
import elf_run  # noqa: E402
import pccir_to_py  # noqa: E402


def run_gcc(src: str, tmp: Path, name: str) -> int:
    c = tmp / f"{name}_gcc.c"
    exe = tmp / f"{name}_gcc"
    c.write_text(src, encoding="utf-8")
    subprocess.check_call(["gcc", "-O1", str(c), "-o", str(exe)])
    return subprocess.call([str(exe)])


def compile_astir(src: str, tmp: Path, name: str, extra_flags=None) -> Path:
    c = tmp / f"{name}.c"
    elf = tmp / f"{name}.elf"
    c.write_text(src, encoding="utf-8")
    cmd = [str(ASTIR_TCC), "-fno-astir-inline", str(c), "-o", str(elf)]
    if extra_flags:
        cmd[1:1] = list(extra_flags)
    subprocess.check_call(cmd)
    return elf


def run_elf(elf: Path) -> int:
    return subprocess.call([sys.executable, str(ELF_RUN), str(elf)])


def test_1_la_c(tmp: Path) -> None:
    src = """\
static void put(int *p, int v) { *p = v; }
static void add2(int *a, int *b) { *a += 1; *b += 10; }
static int rec(int n) { int x = n; if (n > 0) { put(&x, x + rec(n - 1)); } return x; }
int main(void) { int x = 1, y = 0; put(&x, 5); add2(&x, &x); add2(&x, &y); return x + y + rec(4); }
"""
    rc_gcc = run_gcc(src, tmp, "la")
    assert rc_gcc == 37, f"gcc la.c expected 37, got {rc_gcc}"

    elf_stack = compile_astir(src, tmp, "la_stack")
    py_stack = elf_ir.read_elf64_sections(elf_stack.read_bytes())[".pycode"].decode("utf-8")
    assert "SP = _spn" in py_stack and "SP = _sp0" in py_stack, "stack mode missing SP frame"
    assert "ld_i32(_af + 0)" in py_stack, "stack mode should read from _af slot"
    rc_stack = run_elf(elf_stack)
    assert rc_stack == 37, f"ASTIR stack la.c expected 37, got {rc_stack}"

    elf_mirror = compile_astir(src, tmp, "la_mirror", ["-fastir-stack-mirror"])
    py_mirror = elf_ir.read_elf64_sections(elf_mirror.read_bytes())[".pycode"].decode("utf-8")
    assert "SP = _spn" in py_mirror and "SP = _sp0" in py_mirror, "mirror mode missing SP frame"
    assert "return ((x + y) + rec(4))" in py_mirror or "return x" in py_mirror, (
        f"mirror mode should keep scalar locals in Python variables:\n{py_mirror}"
    )
    rc_mirror = run_elf(elf_mirror)
    assert rc_mirror == 37, f"ASTIR mirror la.c expected 37, got {rc_mirror}"
    print(f"PASS Test 1 (la.c): gcc={rc_gcc}, stack={rc_stack}, mirror={rc_mirror}")


def test_2_deep_recursion_overflow(tmp: Path) -> None:
    # 1 local int = 8 B/frame. Default fast stack = 16384 B (2048 frames).
    # Depth 2500 forces >450 frames onto heap fallback.
    src = """\
static void inc(int *p) { *p += 1; }
static int deep(int n) {
    int x = 1;
    inc(&x);
    if (n <= 0) return x;
    return x + deep(n - 1);
}
int main(void) { return deep(2500) & 0xff; }
"""
    rc_gcc = run_gcc(src, tmp, "deep")
    expected = (2501 * 2) & 0xFF
    assert rc_gcc == expected, f"gcc deep expected {expected}, got {rc_gcc}"

    for mode, flags in [("stack", []), ("mirror", ["-fastir-stack-mirror"])]:
        elf = compile_astir(src, tmp, f"deep_{mode}", flags)
        loader = elf_run.ElfLoader([str(tmp)])
        h = loader.load_elf(str(elf))
        mod_ns = loader.handles[h][4]
        sp_before = mod_ns["SP"]
        hp = mod_ns["HP"]
        assert hp - sp_before == 16384, f"default stack size expected 16384, got {hp - sp_before}"
        rc = mod_ns["main"]() & 0xFF
        sp_after = mod_ns["SP"]
        assert rc == expected, f"deep ({mode}) expected {expected}, got {rc}"
        assert sp_after == sp_before, f"deep ({mode}) SP not restored: before={sp_before}, after={sp_after}"
    print(f"PASS Test 2 (deep recursion overflow 2500 frames > 16 KiB): gcc={rc_gcc}, stack={expected}, mirror={expected}, SP restored")


def test_3_keep_c(tmp: Path) -> None:
    src = """\
static int *saved;
void keep(int *p) { saved = p; }
void bump(void) { *saved += 1; }
int f(void) { int x = 1; keep(&x); bump(); return x; }
int main(void) { return f(); }
"""
    rc_gcc = run_gcc(src, tmp, "keep")
    assert rc_gcc == 2, f"gcc keep.c expected 2, got {rc_gcc}"

    elf_stack = compile_astir(src, tmp, "keep_stack")
    rc_stack = run_elf(elf_stack)
    assert rc_stack == 2, f"ASTIR stack keep.c expected 2, got {rc_stack}"

    elf_mirror = compile_astir(src, tmp, "keep_mirror", ["-fastir-stack-mirror"])
    rc_mirror = run_elf(elf_mirror)
    assert rc_mirror == 2, f"ASTIR mirror keep.c expected 2 (escaped callee param -> stack), got {rc_mirror}"
    print(f"PASS Test 3 (keep.c): gcc={rc_gcc}, stack={rc_stack}, mirror={rc_mirror} (escaped callee param -> stack)")


def test_4_same_func_ptr_write(tmp: Path) -> None:
    src = """\
int main(void) { int x = 1; int *p = &x; *p = 3; return x; }
"""
    rc_gcc = run_gcc(src, tmp, "ptrwr")
    assert rc_gcc == 3, f"gcc ptrwr expected 3, got {rc_gcc}"

    elf_stack = compile_astir(src, tmp, "ptrwr_stack")
    rc_stack = run_elf(elf_stack)
    assert rc_stack == 3, f"ASTIR stack ptrwr expected 3, got {rc_stack}"

    elf_mirror = compile_astir(src, tmp, "ptrwr_mirror", ["-fastir-stack-mirror"])
    rc_mirror = run_elf(elf_mirror)
    assert rc_mirror == 3, f"ASTIR mirror ptrwr expected 3 (escaped &x falls back to stack), got {rc_mirror}"
    print(f"PASS Test 4 (*p = 3 same func): gcc={rc_gcc}, stack={rc_stack}, mirror={rc_mirror} (escaped &x -> stack)")


def test_5_setjmp_longjmp(tmp: Path) -> None:
    # PCCIR module calls setjmp -> calls ASTIR function (which has &x stack frame) -> calls PCCIR do_lj (longjmp)
    pccir_src = """\
typedef long jmp_buf[8];
int setjmp(jmp_buf env);
void longjmp(jmp_buf env, int val);

static jmp_buf g_env;

void pccir_do_lj(int val) {
    longjmp(g_env, val);
}

int pccir_entry(int (*mid_fn)(long)) {
    int y = 7;
    int *py = &y;
    *py += 1;
    int r = setjmp(g_env);
    if (r == 0) {
        mid_fn((long)&g_env);
        return 99;
    }
    return r + y;
}
"""
    astir_src = """\
extern void pccir_do_lj(int val);
static void touch(int *p) { *p += 10; }
int astir_mid(long env_addr) {
    int x = 5;
    touch(&x);
    if (env_addr != 0)
        pccir_do_lj(40 + x);
    return x;
}
int main(void) { return 0; }
"""
    pccir_c = tmp / "sj_pccir.c"
    pccir_o = tmp / "sj_pccir.o"
    pccir_c.write_text(pccir_src, encoding="utf-8")
    subprocess.check_call([str(PCCIR_TCC), "-c", str(pccir_c), "-o", str(pccir_o)])
    pccir_py = pccir_to_py.materialize_file(str(pccir_o))

    for mode, flags in [("stack", []), ("mirror", ["-fastir-stack-mirror"])]:
        astir_elf = compile_astir(astir_src, tmp, f"sj_astir_{mode}", flags)
        loader = elf_run.ElfLoader([str(tmp)])
        h = loader.load_elf(str(astir_elf))
        astir_ns = loader.handles[h][4]

        pccir_ns = {}
        exec(compile(pccir_py, f"sj_pccir_{mode}.py", "exec"), pccir_ns)

        # Cross-wire symbols between PCCIR and ASTIR modules
        astir_ns["pccir_do_lj"] = pccir_ns["_pccir_do_lj"]
        mid_addr = crt0.fn_to_addr(astir_ns["astir_mid"])

        sp_astir_0 = astir_ns["SP"]
        sp_pccir_0 = pccir_ns["SP"]
        assert (
            astir_ns["HP"] <= pccir_ns["SP"] or pccir_ns["HP"] <= astir_ns["SP"]
        ), f"ASTIR [{astir_ns['SP']}, {astir_ns['HP']}) and PCCIR [{pccir_ns['SP']}, {pccir_ns['HP']}) stacks overlap!"

        res = pccir_ns["_pccir_entry"](mid_addr)
        # y=8, x=15 -> longjmp(55) -> returns 55 + 8 = 63
        assert res == 63, f"setjmp/longjmp ({mode}) expected 63, got {res}"
        assert astir_ns["SP"] == sp_astir_0, f"ASTIR SP not restored ({mode}): {sp_astir_0} -> {astir_ns['SP']}"
        assert pccir_ns["SP"] == sp_pccir_0, f"PCCIR SP not restored ({mode}): {sp_pccir_0} -> {pccir_ns['SP']}"
    print("PASS Test 5 (setjmp/longjmp PCCIR -> ASTIR frame -> longjmp): res=63, SP restored in both modules (stack & mirror)")


def test_6_mixed_modules_and_heap(tmp: Path) -> None:
    # 6a: ASTIR exe + ASTIR .so (loaded via DT_NEEDED), both allocate on heap and recurse across boundary with &local
    so_src = """\
extern void *malloc(unsigned long sz);
extern void free(void *p);
extern int exe_step(int n, int *acc);

static void so_bump(int *p, int d) { *p += d; }

int so_step(int n, int *acc) {
    int local = n * 2;
    int *buf = (int *)malloc(16);
    buf[0] = local;
    so_bump(&local, 1);
    *acc += local;
    int r = 0;
    if (n > 0) r = exe_step(n - 1, acc);
    int ok = 0;
    if (buf[0] == n * 2) ok = 1;
    free(buf);
    return r + local + ok;
}
"""
    exe_src = """\
extern void *malloc(unsigned long sz);
extern void free(void *p);
extern int so_step(int n, int *acc);

static void exe_bump(int *p, int d) { *p += d; }

int exe_step(int n, int *acc) {
    int local = n * 3;
    int *buf = (int *)malloc(16);
    buf[0] = local;
    exe_bump(&local, 2);
    *acc += local;
    int r = 0;
    if (n > 0) r = so_step(n - 1, acc);
    int ok = 0;
    if (buf[0] == n * 3) ok = 1;
    free(buf);
    return r + local + ok;
}

int main(void) {
    int acc = 0;
    int r = exe_step(10, &acc);
    return (r + acc) & 0xff;
}
"""
    # Compute gcc reference
    gcc_combined = (
        "#include <stdlib.h>\n"
        "int exe_step(int n, int *acc);\n"
        + so_src.replace("extern void *malloc(unsigned long sz);\n", "")
                .replace("extern void free(void *p);\n", "")
                .replace("extern int exe_step(int n, int *acc);\n", "")
        + exe_src.replace("extern void *malloc(unsigned long sz);\n", "")
                 .replace("extern void free(void *p);\n", "")
                 .replace("extern int so_step(int n, int *acc);\n", "")
    )
    rc_gcc = run_gcc(gcc_combined, tmp, "mix_so")

    so_c = tmp / "libmix.c"
    so_path = tmp / "libmix.so"
    exe_c = tmp / "mix_exe.c"
    exe_path = tmp / "mix_exe.elf"
    so_c.write_text(so_src, encoding="utf-8")
    exe_c.write_text(exe_src, encoding="utf-8")
    subprocess.check_call([str(ASTIR_TCC), "-shared", str(so_c), str(ROOT / "libpy.so"), "-o", str(so_path)])
    subprocess.check_call([str(ASTIR_TCC), str(exe_c), str(so_path), "-o", str(exe_path)])

    loader = elf_run.ElfLoader([str(tmp)])
    h_exe = loader.load_elf(str(exe_path))
    exe_ns = loader.handles[h_exe][4]
    so_h = loader.loaded[os.path.realpath(str(so_path))]
    so_ns = loader.handles[so_h][4]
    so_ns["exe_step"] = exe_ns["exe_step"]

    # Separate stacks from heap
    assert exe_ns["HP"] <= so_ns["SP"] or so_ns["HP"] <= exe_ns["SP"], (
        f"exe [{exe_ns['SP']}, {exe_ns['HP']}) and .so [{so_ns['SP']}, {so_ns['HP']}) stacks overlap!"
    )
    sp_exe_0, sp_so_0 = exe_ns["SP"], so_ns["SP"]
    rc_mix = exe_ns["main"]() & 0xFF
    assert rc_mix == rc_gcc, f"exe+.so mix expected {rc_gcc}, got {rc_mix}"
    assert exe_ns["SP"] == sp_exe_0 and so_ns["SP"] == sp_so_0, "SP not restored after exe<->.so recursion"

    # 6b: ASTIR <-> PCCIR cross-module mutual recursion with &local and malloc
    pccir_c = tmp / "mix_pccir.c"
    pccir_o = tmp / "mix_pccir.o"
    pccir_c.write_text(
        "void *malloc(unsigned long sz); void free(void *p);\n"
        "static int (*g_ping)(int, int *);\n"
        "void set_ping(int (*fn)(int, int *)) { g_ping = fn; }\n"
        "static void add1(int *p) { *p += 1; }\n"
        "int pccir_pong(int n, int *acc) {\n"
        "    int v = n + 10;\n"
        "    int *h = (int *)malloc(16);\n"
        "    h[0] = v;\n"
        "    add1(&v);\n"
        "    *acc += v;\n"
        "    int r = 0; if (n > 0) r = g_ping(n - 1, acc);\n"
        "    int ok = 0; if (h[0] == n + 10) ok = 1;\n"
        "    free(h);\n"
        "    return r + v + ok;\n"
        "}\n",
        encoding="utf-8",
    )
    subprocess.check_call([str(PCCIR_TCC), "-c", str(pccir_c), "-o", str(pccir_o)])
    pccir_py = pccir_to_py.materialize_file(str(pccir_o))

    astir_c = tmp / "mix_astir.c"
    astir_elf = tmp / "mix_astir.elf"
    astir_c.write_text(
        "extern void *malloc(unsigned long sz); extern void free(void *p);\n"
        "extern int pccir_pong(int n, int *acc);\n"
        "static void add2(int *p) { *p += 2; }\n"
        "int astir_ping(int n, int *acc) {\n"
        "    int v = n + 20;\n"
        "    int *h = (int *)malloc(16);\n"
        "    h[0] = v;\n"
        "    add2(&v);\n"
        "    *acc += v;\n"
        "    int r = 0; if (n > 0) r = pccir_pong(n - 1, acc);\n"
        "    int ok = 0; if (h[0] == n + 20) ok = 1;\n"
        "    free(h);\n"
        "    return r + v + ok;\n"
        "}\n"
        "int main(void) { int acc = 0; return (astir_ping(8, &acc) + acc) & 0xff; }\n",
        encoding="utf-8",
    )
    subprocess.check_call([str(ASTIR_TCC), str(astir_c), "-o", str(astir_elf)])

    gcc_ap = (
        "#include <stdlib.h>\n"
        "int astir_ping(int n, int *acc);\n"
        "static void add1(int *p) { *p += 1; }\n"
        "int pccir_pong(int n, int *acc) { int v = n + 10; int *h = (int *)malloc(16); h[0] = v; add1(&v); *acc += v; int r = (n > 0) ? astir_ping(n - 1, acc) : 0; int ok = (h[0] == n + 10) ? 1 : 0; free(h); return r + v + ok; }\n"
        "static void add2(int *p) { *p += 2; }\n"
        "int astir_ping(int n, int *acc) { int v = n + 20; int *h = (int *)malloc(16); h[0] = v; add2(&v); *acc += v; int r = (n > 0) ? pccir_pong(n - 1, acc) : 0; int ok = (h[0] == n + 20) ? 1 : 0; free(h); return r + v + ok; }\n"
        "int main(void) { int acc = 0; return (astir_ping(8, &acc) + acc) & 0xff; }\n"
    )
    rc_gcc_ap = run_gcc(gcc_ap, tmp, "mix_ap")

    loader2 = elf_run.ElfLoader([str(tmp)])
    h_a = loader2.load_elf(str(astir_elf))
    a_ns = loader2.handles[h_a][4]
    p_ns = {}
    exec(compile(pccir_py, "mix_pccir.py", "exec"), p_ns)
    a_ns["pccir_pong"] = p_ns["_pccir_pong"]
    p_ns["_set_ping"](crt0.fn_to_addr(a_ns["astir_ping"]))

    assert a_ns["HP"] <= p_ns["SP"] or p_ns["HP"] <= a_ns["SP"], "ASTIR and PCCIR stacks overlap!"
    sp_a0, sp_p0 = a_ns["SP"], p_ns["SP"]
    rc_ap = a_ns["main"]() & 0xFF
    assert rc_ap == rc_gcc_ap, f"ASTIR<->PCCIR expected {rc_gcc_ap}, got {rc_ap}"
    assert a_ns["SP"] == sp_a0 and p_ns["SP"] == sp_p0, "SP not restored in ASTIR<->PCCIR"
    print(f"PASS Test 6 (mixed exe+.so rc={rc_mix}==gcc, ASTIR<->PCCIR rc={rc_ap}==gcc, stacks disjoint, SP restored)")


def test_stack_size_flag_and_pt_gnu_stack(tmp: Path) -> None:
    # Helper C code that returns the address of &x at leaf depth n
    rec_src = """\
static long addr_of(int *p) { return (long)p; }
long leaf_addr(int n) {
    int x = n;
    if (n <= 0) return addr_of(&x);
    return leaf_addr(n - 1);
}
int main(void) { return 0; }
"""
    # 1. Exe with -Wl,-stack=65536
    exe64 = compile_astir(rec_src, tmp, "stk64", ["-Wl,-stack=65536"])
    ro64 = subprocess.check_output(["readelf", "-lW", str(exe64)], text=True)
    m64 = re.search(r"GNU_STACK\s+\S+\s+\S+\s+\S+\s+\S+\s+(0x[0-9a-fA-F]+)\s+(R\s*W\s*E?)", ro64)
    assert m64, f"readelf missing GNU_STACK for -Wl,-stack=65536:\n{ro64}"
    assert int(m64.group(1), 16) == 65536, f"expected MemSiz 65536, got {m64.group(1)}"
    assert "E" not in m64.group(2), f"unexpected PF_X on GNU_STACK: {m64.group(2)}"

    loader64 = elf_run.ElfLoader([str(tmp)])
    h64 = loader64.load_elf(str(exe64))
    ns64 = loader64.handles[h64][4]
    assert ns64["HP"] - ns64["SP"] == 65536, f"expected 65536 fast stack, got {ns64['HP'] - ns64['SP']}"
    # Depth 4000 * 8 = 32000 B fits inside 65536 B fast stack (would overflow 16 KiB!)
    a4000 = ns64["leaf_addr"](4000)
    assert ns64["SP"] <= a4000 < ns64["HP"], f"depth 4000 should stay inside 64 KiB fast stack: {a4000} not in [{ns64['SP']}, {ns64['HP']})"

    # 2. .so with -Wl,-stack=4096
    so4_c = tmp / "stk4.c"
    so4 = tmp / "libstk4.so"
    so4_c.write_text(rec_src, encoding="utf-8")
    subprocess.check_call([str(ASTIR_TCC), "-shared", "-Wl,-stack=4096", str(so4_c), "-o", str(so4)])
    ro4 = subprocess.check_output(["readelf", "-lW", str(so4)], text=True)
    m4 = re.search(r"GNU_STACK\s+\S+\s+\S+\s+\S+\s+\S+\s+(0x[0-9a-fA-F]+)\s+(R\s*W\s*E?)", ro4)
    assert m4, f"readelf missing GNU_STACK for .so -Wl,-stack=4096:\n{ro4}"
    assert int(m4.group(1), 16) == 4096, f"expected MemSiz 4096, got {m4.group(1)}"
    assert "E" not in m4.group(2), f"unexpected PF_X on .so GNU_STACK: {m4.group(2)}"

    h4 = loader64.dlopen(str(so4))
    assert h4 != 0, f"dlopen failed: {loader64.dlerror()}"
    ns4 = loader64.handles[h4][4]
    assert ns4["HP"] - ns4["SP"] == 4096, f"expected 4096 fast stack on .so, got {ns4['HP'] - ns4['SP']}"
    # Depth 400 (3208 B) stays on fast stack; depth 600 (4808 B) spills to heap
    a400 = ns4["leaf_addr"](400)
    a600 = ns4["leaf_addr"](600)
    assert ns4["SP"] <= a400 < ns4["HP"], f"depth 400 should stay in 4 KiB stack: {a400}"
    assert not (ns4["SP"] <= a600 < ns4["HP"]), f"depth 600 should spill to heap outside 4 KiB stack: {a600}"

    # 3. Default (no -Wl,-stack=) -> 16 KiB
    exe_def = compile_astir(rec_src, tmp, "stk_def")
    ro_def = subprocess.check_output(["readelf", "-lW", str(exe_def)], text=True)
    assert "GNU_STACK" not in ro_def, f"unexpected GNU_STACK when no -Wl,-stack=:\n{ro_def}"
    loader_def = elf_run.ElfLoader([str(tmp)])
    h_def = loader_def.load_elf(str(exe_def))
    ns_def = loader_def.handles[h_def][4]
    assert ns_def["HP"] - ns_def["SP"] == 16384, f"default stack expected 16384, got {ns_def['HP'] - ns_def['SP']}"

    # 4. PCCIR exe with -Wl,-stack=65536
    pcc_c = tmp / "pcc_stk64.c"
    pcc_elf = tmp / "pcc_stk64.elf"
    pcc_c.write_text("int main(void) { int x = 1; int *p = &x; return *p; }\n", encoding="utf-8")
    subprocess.check_call([str(PCCIR_TCC), "-Wl,-stack=65536", str(pcc_c), "-o", str(pcc_elf)])
    ro_pcc = subprocess.check_output(["readelf", "-lW", str(pcc_elf)], text=True)
    mp = re.search(r"GNU_STACK\s+\S+\s+\S+\s+\S+\s+\S+\s+(0x[0-9a-fA-F]+)", ro_pcc)
    assert mp and int(mp.group(1), 16) == 65536, f"PCCIR GNU_STACK expected 65536:\n{ro_pcc}"
    pcc_py = pccir_to_py.materialize_file(str(pcc_elf))
    assert "65536" in pcc_py, "pccir_to_py did not pick up PT_GNU_STACK=65536"

    print("PASS PT_GNU_STACK (-Wl,-stack=65536 exe, -Wl,-stack=4096 .so, default 16384, PCCIR 65536, readelf -lW & overflow verified)")


def test_7_fr_benchmark(tmp: Path) -> None:
    src_addr = """\
static void put(int *p, int v) { *p += v; }
static int g(int i) { int x = i; put(&x, 1); return x; }
int main(void) { int s = 0; for (int i = 0; i < 200000; i++) s += g(i) & 1; return s & 0xff; }
"""
    src_noaddr = """\
static int g(int i) { int x = i; x += 1; return x; }
int main(void) { int s = 0; for (int i = 0; i < 200000; i++) s += g(i) & 1; return s & 0xff; }
"""
    rc_gcc = run_gcc(src_addr, tmp, "fr")
    elf_stack = compile_astir(src_addr, tmp, "fr_stack")
    elf_mirror = compile_astir(src_addr, tmp, "fr_mirror", ["-fastir-stack-mirror"])
    elf_noaddr = compile_astir(src_noaddr, tmp, "fr_noaddr")

    results = {}
    for label, elf in [("stack", elf_stack), ("mirror", elf_mirror), ("no_addr", elf_noaddr)]:
        times = []
        for _ in range(3):
            t0 = time.perf_counter()
            rc = run_elf(elf)
            dt = time.perf_counter() - t0
            assert rc == rc_gcc, f"fr.c ({label}) expected {rc_gcc}, got {rc}"
            times.append(dt)
        times.sort()
        results[label] = times[1]  # median of 3
    print(
        f"PASS Test 7 (fr.c 200k calls, rc={rc_gcc}): "
        f"stack={results['stack']:.3f}s, mirror={results['mirror']:.3f}s, no_addr={results['no_addr']:.3f}s"
    )


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="tcc_local_addr_stack_"))
    try:
        test_1_la_c(tmp)
        test_2_deep_recursion_overflow(tmp)
        test_3_keep_c(tmp)
        test_4_same_func_ptr_write(tmp)
        test_5_setjmp_longjmp(tmp)
        test_6_mixed_modules_and_heap(tmp)
        test_stack_size_flag_and_pt_gnu_stack(tmp)
        test_7_fr_benchmark(tmp)
        # Test 8: -fastir-stack-mirror skips reload for const local variables
        c8_src = (
            "int read_c(const int *p) { return *p; }\n"
            "void inc_m(int *p) { *p += 1; }\n"
            "int main(void) {\n"
            "    const int cx = 40;\n"
            "    int mx = 1;\n"
            "    int r = read_c(&cx);\n"
            "    inc_m(&mx);\n"
            "    return r + mx;\n"
            "}\n"
        )
        elf_c8 = compile_astir(c8_src, tmp, "const_mirror", ["-fastir-stack-mirror"])
        py_c8 = elf_ir.read_elf64_sections(elf_c8.read_bytes())[".pycode"].decode("utf-8")
        main_body = py_c8[py_c8.index("def main"):]
        assert "cx = ld_i32(" not in main_body, "const local cx must not reload after call"
        assert "mx = ld_i32(" in main_body, "mutable local mx must reload after call"
        assert run_elf(elf_c8) == 42
        print("PASS Test 8 (const local in -fastir-stack-mirror): no reload for const cx, rc=42")
        # Test 9: -fastir-stack-mirror spills/reloads &local in if/while/for/do-while conditions
        c9_src = (
            "static int bump_lt(int *p, int lim) { *p += 1; return *p < lim; }\n"
            "static int adv(const char **sp) { if (**sp == 'a') { (*sp)++; return 1; } return 0; }\n"
            "int main(void) {\n"
            "    const char *s = \"aab\";\n"
            "    int acc = 0;\n"
            "    if (adv(&s)) acc += (*s == 'a') ? 10 : 0;\n"
            "    if (!adv(&s)) return 99;\n"
            "    if (*s == 'b') acc += 20;\n"
            "    int w = 0;\n"
            "    while (bump_lt(&w, 4)) acc += w;\n"
            "    acc += w;\n"
            "    int f = 0;\n"
            "    for (; bump_lt(&f, 3); ) acc += f;\n"
            "    acc += f;\n"
            "    int d = 0;\n"
            "    do { acc += 1; } while (bump_lt(&d, 3));\n"
            "    acc += d;\n"
            "    return acc;\n"
            "}\n"
        )
        rc_c9_gcc = run_gcc(c9_src, tmp, "cond_mirror_gcc")
        elf_c9 = compile_astir(c9_src, tmp, "cond_mirror", ["-fastir-stack-mirror"])
        rc_c9_mir = run_elf(elf_c9)
        assert rc_c9_mir == rc_c9_gcc, f"Test 9 cond mirror mismatch: mirror={rc_c9_mir} != gcc={rc_c9_gcc}"
        print(f"PASS Test 9 (if/while/for/do-while &local in -fastir-stack-mirror): mirror={rc_c9_mir} == gcc={rc_c9_gcc}")
        # Test 10: -fastir-stack-mirror with callee saving &local in global or returning it (m1, m2, m3)
        m_cases = [
            ("m1_keep_poke",
             "static int *g;\n"
             "static void keep(int *p){ g = p; }\n"
             "static void poke(void){ *g = 7; }\n"
             "int main(void){ int x = 1; keep(&x); poke(); return x == 7 ? 42 : 1; }\n"),
            ("m2_id_ret",
             "static int *id(int *p){ return p; }\n"
             "int main(void){ int x = 1; int *q = id(&x); *q = 5; return x == 5 ? 42 : 1; }\n"),
            ("m3_keep_loop",
             "static int *g;\n"
             "static void keep(int *p){ g = p; }\n"
             "static void inc(void){ (*g)++; }\n"
             "int main(void){ int x = 0, i; keep(&x); for (i = 0; i < 5; i++) inc(); return x == 5 ? 42 : 1; }\n"),
        ]
        for mname, msrc in m_cases:
            rc_g = run_gcc(msrc, tmp, f"{mname}_gcc")
            elf_m = compile_astir(msrc, tmp, f"{mname}_mirror", ["-fastir-stack-mirror"])
            rc_m = run_elf(elf_m)
            assert rc_g == 42 and rc_m == 42, f"Test 10 {mname}: gcc={rc_g}, mirror={rc_m}"
        print("PASS Test 10 (callee-escaped &local m1/m2/m3 in -fastir-stack-mirror): all 3/3 == gcc (42)")
        # Test 11: -fastir-stack-mirror edge cases:
        #   a) const T * cast-away-const on non-const local
        #   b) > 64 mirrored locals in one function (bitmask cap)
        #   c) same-expression call taking &x and reading x (def == mirror)
        over64_body = "".join(f"    int v{i} = {i}; inc(&v{i});\n" for i in range(68))
        edge_cases = [
            ("e1_const_cast_direct",
             "static void sneaky(const int *p){ *(int *)p = 99; }\n"
             "int main(void){ int x = 10; sneaky(&x); return x == 99 ? 42 : 1; }\n"),
            ("e2_const_cast_explicit",
             "static void sneaky(const int *p){ *(int *)p = 99; }\n"
             "int main(void){ int x = 10; sneaky((const int *)&x); return x == 99 ? 42 : 1; }\n"),
            ("e3_over_64_locals",
             "static void inc(int *p){ *p += 1; }\n"
             "int main(void){\n" + over64_body +
             "    return (v0 == 1 && v63 == 64 && v64 == 65 && v67 == 68) ? 42 : 1;\n}\n"),
            ("e4_same_expr_read",
             "static int inc(int *p){ *p += 10; return 1; }\n"
             "int main(void){ int x = 31; return inc(&x) + x; }\n"),
        ]
        for ename, esrc in edge_cases:
            elf_d = compile_astir(esrc, tmp, f"{ename}_def", [])
            elf_m = compile_astir(esrc, tmp, f"{ename}_mirror", ["-fastir-stack-mirror"])
            rc_d = run_elf(elf_d)
            rc_m = run_elf(elf_m)
            assert rc_d == 42 and rc_m == 42, f"Test 11 {ename}: def={rc_d}, mirror={rc_m}"
        print("PASS Test 11 (-fastir-stack-mirror const-cast, >64 locals, same-expr read): all 4/4 == 42")
        print("ALL test_local_addr_stack_frame TESTS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
