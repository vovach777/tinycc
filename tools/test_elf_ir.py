#!/usr/bin/env python3
"""End-to-end separate-compilation ELF test for astir-tcc (.astir / AIR\\x01) and pccir-tcc (.pccir / PIR\\x01)."""

import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from elf_ir import decode_astir_section, decode_pccir_section, read_elf64_sections

MATH_C = """\
int fib(int n) {
    if (n <= 1) return n;
    return fib(n - 1) + fib(n - 2);
}

int sum_odd(int n) {
    int s = 0;
    int i;
    for (i = 0; i < n; i++) {
        if (i % 2 == 0) continue;
        s = s + i;
    }
    return s;
}

double avg_pair(int a, int b) {
    return (a + b) / 2.0;
}
"""

MAIN_C = """\
int fib(int n);
int sum_odd(int n);
double avg_pair(int a, int b);

int main(void) {
    int a = fib(10);
    int b = sum_odd(10);
    double c = avg_pair(a, b);
    return a + b + (int)c;
}
"""



def find_libpy_root() -> str:
    """Resolve LibPy repository root: LIBPY_ROOT env var first, then sibling fallbacks."""
    env_root = os.environ.get("LIBPY_ROOT")
    if env_root:
        cand = os.path.abspath(env_root)
        if os.path.isdir(os.path.join(cand, "libpy")):
            return cand
    for rel in ("../libpy_repo", "../libpy"):
        cand = os.path.abspath(rel)
        if os.path.isdir(os.path.join(cand, "libpy")):
            return cand
    return ""


def main() -> None:
    d = tempfile.mkdtemp(prefix="tcc_ast2ast_test_")
    try:
        math_c = os.path.join(d, "part_math.c")
        main_c = os.path.join(d, "part_main.c")
        open(math_c, "w").write(MATH_C)
        open(main_c, "w").write(MAIN_C)

        # 1. ASTIR separate compile + link -> ELF -> Python -> EXIT=120
        m_a = os.path.join(d, "m_a.o")
        n_a = os.path.join(d, "n_a.o")
        elf_a = os.path.join(d, "app_astir.elf")
        py_a = os.path.join(d, "app_astir.py")
        subprocess.check_call(["./astir-tcc", "-c", math_c, "-o", m_a])
        subprocess.check_call(["./astir-tcc", "-c", main_c, "-o", n_a])
        subprocess.check_call(["./astir-tcc", m_a, n_a, "-o", elf_a])
        subprocess.check_call([sys.executable, "tools/astir_to_py.py", elf_a, py_a])
        rc_a = subprocess.call([sys.executable, py_a])
        assert rc_a == 120, f"ASTIR expected rc=120, got {rc_a}"
        sec_a = read_elf64_sections(open(elf_a, "rb").read())[".astir"]
        txt_a = decode_astir_section(sec_a)
        print(f"PASS ASTIR ELF: rc={rc_a}, .astir={len(sec_a)} B (text={len(txt_a)} B, {len(sec_a)/len(txt_a):.1%})")

        # 1b. Dynamic .so + DT_NEEDED + in-linker materialized .pycode
        so_a = os.path.join(d, "libmath.so")
        dyn_a = os.path.join(d, "app_dyn.elf")
        subprocess.check_call(["./astir-tcc", "-shared", m_a, "-o", so_a])
        subprocess.check_call(["./astir-tcc", n_a, so_a, "-o", dyn_a])
        assert ".pycode" not in read_elf64_sections(open(m_a, "rb").read()), ".o must not contain .pycode"
        assert ".pycode" in read_elf64_sections(open(so_a, "rb").read()), ".so must contain .pycode"
        assert ".pycode" in read_elf64_sections(open(dyn_a, "rb").read()), "exe must contain .pycode"
        rc_dyn = subprocess.call([sys.executable, "tools/elf_run.py", dyn_a])
        assert rc_dyn == 120, f"ASTIR DYN expected rc=120, got {rc_dyn}"
        rc_stat = subprocess.call([sys.executable, "tools/elf_run.py", elf_a])
        assert rc_stat == 120, f"ASTIR STATIC elf_run expected rc=120, got {rc_stat}"
        print(f"PASS ASTIR .so + DT_NEEDED + .pycode: dyn_rc={rc_dyn}, static_rc={rc_stat}")

        # 1c. Goto -> try/except bench (tools/test_goto.c, expected rc=6)
        goto_elf = os.path.join(d, "test_goto.elf")
        subprocess.check_call(["./astir-tcc", "tools/test_goto.c", "-o", goto_elf])
        rc_goto = subprocess.call([sys.executable, "tools/elf_run.py", goto_elf])
        assert rc_goto == 6, f"ASTIR GOTO expected rc=6, got {rc_goto}"
        print(f"PASS ASTIR GOTO (try/except): rc={rc_goto}")

        # 1d. Mixed Python (.py -> py2o.py -> .o) + C (.c -> astir-tcc -c -> .o) -> .so -> app.elf
        py_mod = os.path.join(d, "py_mem.py")
        py_o = os.path.join(d, "py_mem.o")
        mix_so = os.path.join(d, "libpy_mix.so")
        mix_c = os.path.join(d, "app_mix.c")
        mix_o = os.path.join(d, "app_mix.o")
        mix_elf = os.path.join(d, "app_mix.elf")
        open(py_mod, "w").write(
            "import struct as _struct\n"
            "def malloc(n): return builtin_malloc(n)\n"
            "def free(p): builtin_free(p)\n"
            "def mem_set32(p, idx, val): _struct.pack_into('<i', builtin_mem, p + idx * 4, int(val))\n"
            "def mem_get32(p, idx): return _struct.unpack_from('<i', builtin_mem, p + idx * 4)[0]\n"
        )
        open(mix_c, "w").write(
            "int fib(int); int sum_odd(int); long malloc(long); void free(long);\n"
            "void mem_set32(long, int, int); int mem_get32(long, int);\n"
            "int main(void){ long p=malloc(16); mem_set32(p,0,fib(10)); mem_set32(p,1,sum_odd(10));\n"
            "  int r=mem_get32(p,0)+mem_get32(p,1); free(p); return r; }\n"
        )
        subprocess.check_call([sys.executable, "tools/py2o.py", py_mod, py_o])
        subprocess.check_call(["./astir-tcc", "-shared", py_o, m_a, "-o", mix_so])
        subprocess.check_call(["./astir-tcc", "-c", mix_c, "-o", mix_o])
        subprocess.check_call(["./astir-tcc", mix_o, mix_so, "-o", mix_elf])
        rc_mix = subprocess.call([sys.executable, "tools/elf_run.py", mix_elf])
        assert rc_mix == 80, f"MIX expected rc=80, got {rc_mix}"
        print(f"PASS MIXED PY+C .so + LibPy FlatMemory: rc={rc_mix}")

        # 1c2. __asm__(python): top-level, basic, extended (%0/%[name]/%%), static inline & header macros
        asm_c = os.path.join(d, "test_asm.c")
        asm_o = os.path.join(d, "test_asm.o")
        asm_elf = os.path.join(d, "test_asm.elf")
        open(asm_c, "w").write(
            '#include "libpy_asm.h"\n'
            'static inline int py_mod_abs(int a, int m) {\n'
            '  int r;\n'
            '  __asm__("    if %[x] < 0:\\n        %[out] = (-%[x]) %% %[m]\\n    else:\\n        %[out] = %[x] %% %[m]\\n"\n'
            '          : [out] "=r"(r) : [x] "r"(a), [m] "r"(m) : "cc");\n'
            '  return r;\n'
            '}\n'
            'int main(void) {\n'
            '  long p = py_malloc(16); py_store_i32(p, 40); int v = py_load_i32(p); py_free(p);\n'
            '  int h = (int)PY_FLOOR(py_hypot(3.0, 4.0) + 0.5);\n'
            '  int md = py_mod_abs(-17, 5);\n'
            '  int s = 0; __asm__("s = v + h + md");\n'
            '  return s;\n'
            '}\n'
        )
        subprocess.check_call(["./astir-tcc", "-Iinclude", "-c", asm_c, "-o", asm_o])
        subprocess.check_call(["./astir-tcc", asm_o, "-o", asm_elf])
        rc_asm = subprocess.call([sys.executable, "tools/elf_run.py", asm_elf])
        assert rc_asm == 47, f"ASM expected rc=47, got {rc_asm}"
        print(f"PASS ASTIR __asm__(python) + include/libpy_asm.h: rc={rc_asm}")

        # 1d. Full ELF64 libpy.so (ET_DYN) + C libmath.so linked via DT_NEEDED
        libpy_repo = find_libpy_root()
        if libpy_repo and os.path.exists(os.path.join(libpy_repo, "libpy", "process.py")):
            libpy_so = os.path.join(d, "libpy.so")
            subprocess.check_call([sys.executable, "tools/build_libpy_so.py", libpy_repo, libpy_so, "./astir-tcc"])
            lp_c = os.path.join(d, "app_libpy.c")
            lp_o = os.path.join(d, "app_libpy.o")
            lp_elf = os.path.join(d, "app_libpy.elf")
            open(lp_c, "w").write(
                "int malloc(int); void free(int); int putchar(int);\n"
                "double sqrt(double); double floor(double); double fabs(double);\n"
                "int fib(int);\n"
                "int main(void) {\n"
                "  int p1 = malloc(64); int p2 = malloc(64); int ok = 0;\n"
                "  if (p1 > 0) { if (p2 > p1) { ok = 1; } }\n"
                "  free(p1); free(p2);\n"
                "  int s = (int)floor(sqrt(81.0) + 0.5);\n"
                "  int f = (int)fabs(-3.0);\n"
                "  if (ok) { putchar(79); putchar(75); putchar(10); }\n"
                "  return s + f + fib(6) + ok;\n"
                "}\n"
            )
            subprocess.check_call(["./astir-tcc", "-c", lp_c, "-o", lp_o])
            subprocess.check_call(["./astir-tcc", lp_o, libpy_so, so_a, "-o", lp_elf])
            p_lp = subprocess.run([sys.executable, "tools/elf_run.py", lp_elf], capture_output=True, text=True)
            assert p_lp.returncode == 21, f"LIBPY expected rc=21, got {p_lp.returncode} stderr={p_lp.stderr!r}"
            assert p_lp.stdout == "OK\n", f"LIBPY expected stdout='OK\\n', got {p_lp.stdout!r}"
            print(f"PASS ELF64 libpy.so + libmath.so (DT_NEEDED): rc={p_lp.returncode} stdout={p_lp.stdout.strip()!r}")

            # 1e. Pure-C port of LibPy via __asm__(python) -> astir-tcc -shared -> libpy_c.so (no py2o.py!)
            libpy_c_so = os.path.join(d, "libpy_c.so")
            subprocess.check_call([sys.executable, "tools/gen_libpy_c.py", libpy_repo, libpy_c_so, "./astir-tcc"])
            lpc_c = os.path.join(d, "app_libpy_c.c")
            lpc_o = os.path.join(d, "app_libpy_c.o")
            lpc_elf = os.path.join(d, "app_libpy_c.elf")
            open(lpc_c, "w").write(
                '#include "libpy_asm.h"\n'
                'long malloc(long); void free(long); long memset(long, int, long);\n'
                'long memcpy(long, long, long); int memcmp(long, long, long); long strlen(long);\n'
                'int putchar(int); double pow(double, double); double sqrt(double);\n'
                'int main(void) {\n'
                '  long p1 = malloc(32); long p2 = malloc(32);\n'
                '  memset(p1, 65, 8); py_store_u8(p1 + 8, 0); memcpy(p2, p1, 9);\n'
                '  int eq = 0; if (memcmp(p1, p2, 8) == 0) { if (strlen(p2) == 8) { eq = 1; } }\n'
                '  py_store_i32(p1, 42); int v = py_load_i32(p1); free(p1); free(p2);\n'
                '  int m1 = (int)PY_FLOOR(pow(2.0, 3.0) + sqrt(16.0));\n'
                '  int m2 = (int)PY_FLOOR(py_hypot(3.0, 4.0));\n'
                '  if (eq) { putchar(79); putchar(75); putchar(10); }\n'
                '  return v + m1 + m2 + eq;\n'
                '}\n'
            )
            subprocess.check_call(["./astir-tcc", "-Iinclude", "-c", lpc_c, "-o", lpc_o])
            subprocess.check_call(["./astir-tcc", lpc_o, libpy_c_so, "-o", lpc_elf])
            p_lpc = subprocess.run([sys.executable, "tools/elf_run.py", lpc_elf], capture_output=True, text=True)
            assert p_lpc.returncode == 60, f"LIBPY_C expected rc=60, got {p_lpc.returncode} stderr={p_lpc.stderr!r}"
            assert p_lpc.stdout == "OK\n", f"LIBPY_C expected stdout='OK\\n', got {p_lpc.stdout!r}"
            print(f"PASS ELF64 libpy_c.so (pure C __asm__ port, no py2o.py): rc={p_lpc.returncode} stdout={p_lpc.stdout.strip()!r}")

        # 2. PCCIR separate compile + link -> ELF -> decode -> optional cc2.python.exe -> EXIT=120
        m_p = os.path.join(d, "m_p.o")
        n_p = os.path.join(d, "n_p.o")
        elf_p = os.path.join(d, "app_pccir.elf")
        subprocess.check_call(["./pccir-tcc", "-c", math_c, "-o", m_p])
        subprocess.check_call(["./pccir-tcc", "-c", main_c, "-o", n_p])
        subprocess.check_call(["./pccir-tcc", m_p, n_p, "-o", elf_p])
        sec_p = read_elf64_sections(open(elf_p, "rb").read())[".pccir"]
        txt_p = decode_pccir_section(sec_p)
        assert "_fib" in txt_p and "_main" in txt_p, "Decoded PCCIR missing symbols"
        print(f"PASS PCCIR ELF: .pccir={len(sec_p)} B (text={len(txt_p)} B, {len(sec_p)/len(txt_p):.1%})")

        pccir_dir = os.path.join(d, "pccir_run")
        os.makedirs(pccir_dir, exist_ok=True)
        py_p = os.path.join(pccir_dir, "app_pccir.py")
        subprocess.check_call([sys.executable, "tools/pccir_to_py.py", elf_p, py_p])
        env_p = os.environ.copy()
        if libpy_repo:
            env_p["PYTHONPATH"] = libpy_repo + os.pathsep + os.path.dirname(os.path.abspath(__file__))
        else:
            env_p["PYTHONPATH"] = os.path.dirname(os.path.abspath(__file__))
        rc_p = subprocess.call([sys.executable, py_p], env=env_p)
        assert rc_p == 120, f"PCCIR expected rc=120, got {rc_p}"
        print(f"PASS PCCIR -> tools/pccir_to_py.py: rc={rc_p}")
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    main()
